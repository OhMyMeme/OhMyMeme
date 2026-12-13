import hashlib
import json
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from ohmymeme.adapters.config_store import locked_file
from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.adapters.security.secret_box import decrypt_data, encrypt_data
from ohmymeme.domain.errors import GitHubSourceError
from ohmymeme.domain.plugin_repository import OFFICIAL_URL, repository_url


class PluginRepositoryStore:
    # 独立保存自定义来源，随应用数据目录跨进程锁定。
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "plugin-repositories.json"
        self._token = self.path.with_name("github-token.json")
        self._access_lock = threading.RLock()
        self._retry_at = 0
        self._scope = None

    # 凭据独立加密保存，不进入普通设置、日志或插件配置分享。
    def set_token(self, token):
        with self._access_lock:
            if token is None:
                self._token.unlink(missing_ok=True)
            else:
                if not re.fullmatch(r"[A-Za-z0-9_\-]{1,512}", token):
                    raise GitHubSourceError("github_token_invalid")
                atomic_json_write(self._token, {"encrypted": encrypt_data(token)})
            self._scope = None
            self._retry_at = 0

    # 加密文件损坏时仍允许替换或清除，不能静默改成匿名请求。
    def token_configured(self):
        return self._token.exists()

    # 以随机盐密文的摘要隔离缓存和限流窗口，不保存明文指纹。
    def access_scope(self):
        with self._access_lock:
            try:
                if self._token.is_symlink() or self._token.stat().st_size > 4096:
                    raise GitHubSourceError("github_token_unavailable")
                scope = hashlib.sha256(self._token.read_bytes()).hexdigest()
            except FileNotFoundError:
                scope = "anonymous"
            except OSError:
                raise GitHubSourceError("github_token_unavailable") from None
            if self._scope != scope:
                self._scope = scope
                self._retry_at = 0
            return scope

    # 每次 API 调用前核验当前凭据代次和 GitHub 指定的重试时间。
    def token_for(self, scope):
        with self._access_lock:
            if scope != self.access_scope():
                raise GitHubSourceError("github_token_unavailable")
            if self._retry_at > time.time():
                raise GitHubSourceError("github_rate_limited", retry_at=self._retry_at)
            if scope == "anonymous":
                return ""
            try:
                document = json.loads(self._token.read_bytes())
                encrypted = document["encrypted"]
                if not isinstance(encrypted, str):
                    raise ValueError
                token = decrypt_data(encrypted)
                if not token:
                    raise ValueError
                return token
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                raise GitHubSourceError("github_token_unavailable") from None

    # 旧请求迟到的限流信息不影响新凭据。
    def rate_limited(self, scope, retry_at):
        with self._access_lock:
            if self._scope == scope:
                self._retry_at = max(self._retry_at, retry_at)

    # 每个规范化仓库地址仅保留最近一次成功的索引。
    def _cache_path(self, url):
        key = hashlib.sha256(url.casefold().encode()).hexdigest()
        return self.path.parent / "plugin-index-cache" / (key + ".json")

    # 缓存不可读或状态异常时按未命中处理。
    def cached_index(self, url, scope):
        path = self._cache_path(url)
        try:
            if path.is_symlink() or path.stat().st_size > 4 * 1024 * 1024:
                return None
            data = json.loads(path.read_bytes())
            if isinstance(data, dict) and data.get("scope") == scope:
                if scope != "anonymous":
                    encrypted = data.get("encrypted")
                    if not isinstance(encrypted, str):
                        return None
                    data["index"] = json.loads(decrypt_data(encrypted))
                return data
        except (OSError, ValueError, RecursionError):
            pass
        return None

    # 缓存写入失败不影响已经校验的在线结果。
    def cache_index(self, url, scope, index, fetched_at):
        try:
            data = {"scope": scope, "fetched_at": fetched_at}
            if scope == "anonymous":
                data["index"] = index
            else:
                data["encrypted"] = encrypt_data(json.dumps(index, ensure_ascii=False))
            atomic_json_write(self._cache_path(url), data)
        except (OSError, ValueError):
            pass

    def _read(self):
        # 缺失的状态只投影内置来源，损坏时保留现场。
        official = {
            "id": "official",
            "url": OFFICIAL_URL,
            "name": "OhMyMeme Plugins",
            "builtin": True,
        }
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return [official]
        except (ValueError, UnicodeError) as error:
            raise GitHubSourceError("repository_store_invalid") from error
        if (
            not isinstance(data, dict)
            or type(data.get("schema_version")) is not int
            or data["schema_version"] != 1
            or not isinstance(data.get("repositories"), list)
        ):
            raise GitHubSourceError("repository_store_invalid")
        rows = [official]
        ids, urls = {official["id"]}, {OFFICIAL_URL.casefold()}
        for row in data["repositories"]:
            if (
                not isinstance(row, dict)
                or set(row) != {"id", "url", "name", "builtin"}
                or not isinstance(row["id"], str)
                or not re.fullmatch(r"[a-f0-9]{32}", row["id"])
                or row["id"] in ids
                or row["builtin"] is not False
                or not isinstance(row["name"], str)
                or not 0 < len(row["name"]) <= 120
                or repository_url(row["url"]) != row["url"]
                or row["url"].casefold() in urls
            ):
                raise GitHubSourceError("repository_store_invalid")
            rows.append(row)
            ids.add(row["id"])
            urls.add(row["url"].casefold())
        return rows

    @contextmanager
    def locked(self):
        # 调用方在同一租约内复核选择或原子更新仓库来源。
        lock = self.path.with_name(self.path.name + ".lock")
        if any(path.is_symlink() or path.is_junction() for path in (self.path, lock)):
            raise GitHubSourceError("repository_store_invalid")
        with locked_file(self.path):
            yield self._read()

    def list(self):
        # 状态查看不访问仓库。
        with self.locked() as rows:
            return rows

    def write(self, rows):
        # 调用方须持有来源状态锁。
        atomic_json_write(
            self.path,
            {
                "schema_version": 1,
                "repositories": [row for row in rows if not row["builtin"]],
            },
        )
