import base64
import binascii
import hashlib
import http.client
import json
import math
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from contextlib import contextmanager
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from ohmymeme.domain.errors import GitHubSourceError
from ohmymeme.domain.plugin_repository import (
    repository_slug,
    repository_url,
    validate_repository_index,
)

from .isolated_runtime import payload_digest

MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
ASSET_PREFIX = "OhMyMeme-extension-"
PLUGIN_ID = re.compile(r"[a-z][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*")
ASSET_SUFFIX = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9._+\-]{0,63})-"
    r"([A-Za-z0-9_.]+-[A-Za-z0-9_.]+-[A-Za-z0-9_.]+)\.zip"
)
ASSET_HOSTS = {
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
    "github-releases.githubusercontent.com",
}


# 仓库必须是精确 owner/repo，前端不能提供下载 URL。
def _repo(value):
    if not isinstance(value, str):
        raise GitHubSourceError("invalid_repo")
    value = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", value):
        raise GitHubSourceError("invalid_repo")
    if any(part in (".", "..") for part in value.split("/")):
        raise GitHubSourceError("invalid_repo")
    return value


# ref 是 Release tag 或明确 HEAD，不接受任意网络地址。
def _ref(value):
    if not isinstance(value, str):
        raise GitHubSourceError("invalid_ref")
    value = value.strip()
    if value.startswith("refs/tags/"):
        value = value[10:]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/+\-]{0,199}", value) or any(
        part in ("", ".", "..") for part in value.split("/")
    ):
        raise GitHubSourceError("invalid_ref")
    return "HEAD" if value.upper() == "HEAD" else value


# 每一跳都限制为 HTTPS 官方 API 或 Release 资产主机，不跟随任意重定向。
def _verify_url(url, metadata=False):
    parsed = urllib.parse.urlsplit(url)
    try:
        valid_port = parsed.port in (None, 443)
    except ValueError:
        valid_port = False
    hosts = {"api.github.com"} if metadata else ASSET_HOSTS
    if (
        parsed.scheme != "https"
        or parsed.hostname not in hosts
        or parsed.username is not None
        or parsed.password is not None
        or not valid_port
        or parsed.fragment
        or (
            parsed.hostname == "github.com" and "/releases/download/" not in parsed.path
        )
    ):
        raise GitHubSourceError("blocked_github_url")


class _Redirects(urllib.request.HTTPRedirectHandler):
    # 默认 opener 在发送跳转请求前执行同一主机边界。
    def __init__(self, metadata):
        self.metadata = metadata

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _verify_url(newurl, self.metadata)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        # 仓库改名时仅允许已复核的同源 API 跳转继续使用认证额度。
        if self.metadata and redirected is not None:
            _verify_url(redirected.full_url, metadata=True)
            auth = req.get_header("Authorization")
            if auth:
                redirected.add_unredirected_header("Authorization", auth)
        return redirected


# JSON 不允许重复键或 NaN，避免证据在解析时被覆盖。
def _json(raw):
    if len(raw) > MAX_METADATA_BYTES:
        raise GitHubSourceError("github_response_too_large")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise GitHubSourceError("invalid_github_metadata")
            result[key] = value
        return result

    def invalid(value):
        raise GitHubSourceError("invalid_github_metadata")

    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    except (ValueError, UnicodeError, RecursionError):
        raise GitHubSourceError("invalid_github_metadata") from None


# Retry-After 支持相对秒数与 HTTP 日期，过期的日期交由后续规则处理。
def _retry_after(value, now):
    if value.isascii() and value.isdecimal():
        try:
            return now + int(value)
        except ValueError:
            return None
    try:
        date = parsedate_to_datetime(value)
        return int(date.replace(tzinfo=date.tzinfo or timezone.utc).timestamp())
    except (ValueError, OverflowError, OSError):
        return None


# 只检查有限长度内的错误消息，原文不进入稳定错误。
def _rate_limit_message(response):
    try:
        body = response.read(MAX_ERROR_BYTES + 1)
    except (http.client.HTTPException, OSError, ValueError):
        return False
    if len(body) > MAX_ERROR_BYTES:
        return False
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        message = body.decode("utf-8", errors="replace")
    else:
        message = document.get("message") if isinstance(document, dict) else None
    return isinstance(message, str) and bool(
        re.search(r"\brate[ -]limit\b|\babuse detection\b", message, re.IGNORECASE)
    )


class FetchedPackage:
    # 仅在 fetch 的 with 作用域中有效；宿主自行调用 install_zip 并记录 metadata。
    def __init__(self, package_file, metadata):
        self.package_file = Path(package_file)
        self.metadata = metadata


class GithubSource:
    # opener(url) 注入返回带 read/geturl/headers 的上下文响应，不接收前端 URL。
    def __init__(
        self,
        data_dir,
        opener=None,
        target_tags=None,
        *,
        packages,
        token_provider=None,
        on_rate_limit=None,
    ):
        self._target_tags = set(
            target_tags if target_tags is not None else ("py3-none-any",)
        )
        self.data_dir = Path(data_dir).resolve()
        self._opener = opener
        self._packages = packages
        self._token_provider = token_provider
        self._on_rate_limit = on_rate_limit

    def read_index(self, address):
        # 仅从所选仓库默认分支读取根索引，沿用 GitHub API 主机边界。
        address = repository_url(address)
        url = (
            "https://api.github.com/repos/"
            + repository_slug(address)
            + "/contents/index.json"
        )
        try:
            with self._open(url, metadata=True) as response:
                document = _json(
                    b"".join(
                        self._chunks(response, url, MAX_METADATA_BYTES, metadata=True)
                    )
                )
        except urllib.error.HTTPError as error:
            reason = (
                "repository_index_missing"
                if error.code == 404
                else "github_request_failed"
            )
            raise GitHubSourceError(reason) from None
        except (OSError, http.client.HTTPException):
            raise GitHubSourceError("github_request_failed") from None
        if (
            not isinstance(document, dict)
            or document.get("type") != "file"
            or document.get("path") != "index.json"
            or document.get("encoding") != "base64"
            or not isinstance(document.get("content"), str)
        ):
            raise GitHubSourceError("invalid_repository_index")
        try:
            raw = base64.b64decode(
                "".join(document["content"].splitlines()), validate=True
            )
            return validate_repository_index(_json(raw), address)
        except (binascii.Error, ValueError) as error:
            if (
                isinstance(error, GitHubSourceError)
                and error.reason == "repository_identity_mismatch"
            ):
                raise
            raise GitHubSourceError("invalid_repository_index") from error

    # 注入网络只用于测试；默认 opener 的重定向同样受到逐跳校验。
    def _open(self, url, metadata=False):
        _verify_url(url, metadata)
        token = (
            self._token_provider()
            if metadata and self._token_provider is not None
            else ""
        )
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "OhMyMeme-SDK3",
                "Accept": "application/vnd.github+json",
            },
        )
        if token:
            if not re.fullmatch(r"[A-Za-z0-9._~+/\-]+=*", token):
                raise GitHubSourceError("github_token_invalid")
            request.add_unredirected_header("Authorization", "Bearer " + token)
        try:
            if self._opener is not None:
                return self._opener(url)
            return urllib.request.build_opener(_Redirects(metadata)).open(
                request, timeout=30
            )
        except urllib.error.HTTPError as error:
            if not metadata:
                raise
            return error

    # GitHub API 限流可以同时附带次级限制与主配额重置时间。
    def _check_metadata_status(self, response, status):
        if status == 401:
            raise GitHubSourceError("github_token_invalid")
        if status not in (403, 429):
            return
        headers = {
            key.lower(): value.strip()
            for key, value in (getattr(response, "headers", None) or {}).items()
        }
        retry_header = headers.get("retry-after")
        exhausted = headers.get("x-ratelimit-remaining") == "0"
        if (
            status == 403
            and retry_header is None
            and not exhausted
            and not _rate_limit_message(response)
        ):
            raise GitHubSourceError("github_forbidden")

        now = math.ceil(time.time())
        retry_at = _retry_after(retry_header, now) if retry_header else None
        if exhausted:
            try:
                reset = int(headers.get("x-ratelimit-reset", ""))
            except ValueError:
                reset = 0
            if reset > now:
                retry_at = max(retry_at or now, reset)
        if retry_at is None or retry_at < now:
            retry_at = now + 60
        if self._on_rate_limit is not None:
            self._on_rate_limit(retry_at)
        raise GitHubSourceError("github_rate_limited", retry_at=retry_at)

    # 先核对响应地址和声明长度，再按块限制实际响应字节。
    def _chunks(self, response, url, limit, metadata=False):
        _verify_url(getattr(response, "geturl", lambda: url)(), metadata)
        status = getattr(response, "status", 200)
        if status != 200:
            if metadata:
                self._check_metadata_status(response, status)
            raise urllib.error.HTTPError(url, status, "GitHub HTTP error", {}, None)
        length = getattr(response, "headers", {}).get("Content-Length")
        if length is not None:
            try:
                if int(length) < 0 or int(length) > limit:
                    raise GitHubSourceError("github_response_too_large")
            except ValueError as error:
                if isinstance(error, GitHubSourceError):
                    raise
                raise GitHubSourceError("invalid_github_metadata") from error
        total = 0
        while chunk := response.read(65536):
            total += len(chunk)
            if total > limit:
                raise GitHubSourceError("github_response_too_large")
            yield chunk
        if metadata and length is not None and total != int(length):
            raise GitHubSourceError("github_request_failed")

    # 按显式 tag 或最新稳定版检查单个插件。
    def inspect(self, repo, ref, plugin_id):
        if not isinstance(plugin_id, str) or not PLUGIN_ID.fullmatch(plugin_id):
            raise GitHubSourceError("invalid_plugin_id")
        return self._inspect(repo, ref, plugin_id)

    # 从同一份 Release 元数据投影候选项，隐藏下载地址。
    def discover(self, repo):
        inspected = self._inspect(repo, None, None)
        return {
            "ref": inspected["ref"],
            "candidates": [
                {
                    key: asset[key]
                    for key in (
                        "plugin_id",
                        "label",
                        "name",
                        "version",
                        "target_tag",
                        "size",
                        "preview",
                    )
                }
                for asset in inspected["assets"]
            ],
        }

    # 显式 tag 查不到时仍可提示需要构建，latest 查不到时报告发现失败。
    def _release(self, repo, ref):
        endpoint = (
            "latest" if ref is None else "tags/" + urllib.parse.quote(ref, safe="")
        )
        url = f"https://api.github.com/repos/{repo}/releases/{endpoint}"
        try:
            with self._open(url, metadata=True) as response:
                release = _json(
                    b"".join(
                        self._chunks(response, url, MAX_METADATA_BYTES, metadata=True)
                    )
                )
        except urllib.error.HTTPError as error:
            if error.code == 404 and ref is not None:
                return None
            raise GitHubSourceError("github_request_failed", str(error.code)) from None
        except (OSError, http.client.HTTPException):
            raise GitHubSourceError("github_request_failed") from None
        if not isinstance(release, dict) or not isinstance(release.get("assets"), list):
            raise GitHubSourceError("invalid_github_metadata")
        return release

    # 单插件检查与发现共用 Release 读取及资产校验。
    def _inspect(self, repo, ref, plugin_id):
        repo = _repo(repo)
        if ref is not None:
            ref = _ref(ref)
        release = None if ref == "HEAD" else self._release(repo, ref)
        if ref is None:
            if (
                release is None
                or release.get("draft") is not False
                or release.get("prerelease") is not False
            ):
                raise GitHubSourceError("invalid_github_metadata")
            tag = release.get("tag_name")
            ref = _ref(tag)
            if ref == "HEAD" or ref != tag:
                raise GitHubSourceError("release_ref_mismatch")
        elif release is not None and release.get("tag_name") != ref:
            raise GitHubSourceError("release_ref_mismatch")
        resolved_ref = "HEAD" if release is None else ref
        result = {
            "repo": repo,
            "ref": resolved_ref,
            "plugin_id": plugin_id,
            "assets": [],
            "source": {
                "kind": "github-release",
                "repo": repo,
                "ref": resolved_ref,
                "requested_ref": ref,
                "release_verified": False,
            },
        }
        if release is not None and release.get("draft") is not True:
            result["source"]["release_id"] = release.get("id")
            names = set()
            for asset in release["assets"]:
                parsed = self._asset(repo, ref, plugin_id, asset)
                if parsed is not None:
                    if parsed["name"] in names:
                        raise GitHubSourceError("ambiguous_release_asset")
                    names.add(parsed["name"])
                    # 比对的是 Release/附件元数据快照，字节摘要仍在下载时另行确认。
                    evidence = json.dumps([release.get("id"), parsed], sort_keys=True)
                    parsed["preview"] = hashlib.sha256(evidence.encode()).hexdigest()
                    result["assets"].append(parsed)
        if not result["assets"]:
            result.update(
                error="payload_build_required",
                message=(
                    "没有当前平台的 SDK3 Release ZIP；请发布离线载荷或托管环境安装包"
                ),
            )
        return result

    # 严格消费通用 extension 文件名，URL 必须属于当前 repo/tag 的该资产。
    def _asset(self, repo, ref, plugin_id, asset):
        if not isinstance(asset, dict) or not isinstance(asset.get("name"), str):
            return None
        name = asset["name"]
        if not name.startswith(ASSET_PREFIX):
            return None
        filename = name[len(ASSET_PREFIX) :]
        if plugin_id is None:
            # ID 和版本都可含 -v，无法唯一解释的制品留给本地 ZIP。
            identities = []
            for separator in re.finditer("-v", filename[:130]):
                identity = filename[: separator.start()]
                if PLUGIN_ID.fullmatch(identity) and ASSET_SUFFIX.fullmatch(
                    filename[separator.end() :]
                ):
                    identities.append(identity)
            if len(identities) != 1:
                return None
            plugin_id = identities[0]
        prefix = plugin_id + "-v"
        if not filename.startswith(prefix):
            return None
        match = ASSET_SUFFIX.fullmatch(filename[len(prefix) :])
        if match is None or match[2] not in self._target_tags:
            return None
        url = asset.get("browser_download_url")
        if not isinstance(url, str):
            raise GitHubSourceError("invalid_github_metadata")
        _verify_url(url)
        path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
        expected = "/" + repo + "/releases/download/" + ref + "/" + name
        expected_repo, expected_asset = expected.split("/releases/download/", 1)
        actual_repo, separator, actual_asset = path.partition("/releases/download/")
        if (
            urllib.parse.urlsplit(url).hostname != "github.com"
            or not separator
            or actual_repo.casefold() != expected_repo.casefold()
            or actual_asset != expected_asset
        ):
            raise GitHubSourceError("asset_source_mismatch")
        size = asset.get("size")
        if type(size) is not int or not 0 < size <= MAX_DOWNLOAD_BYTES:
            raise GitHubSourceError("asset_size_invalid")
        digest = asset.get("digest")
        if digest is not None and not re.fullmatch(
            r"sha256:[a-fA-F0-9]{64}", str(digest)
        ):
            raise GitHubSourceError("asset_digest_invalid")
        label = asset.get("label")
        return {
            "plugin_id": plugin_id,
            "label": (
                label.strip() if isinstance(label, str) and label.strip() else None
            ),
            "name": name,
            "version": match[1],
            "target_tag": match[2],
            "size": size,
            "url": url,
            "digest": digest,
            "asset_id": asset.get("id"),
            "updated_at": asset.get("updated_at"),
        }

    # 核对附件身份及交付模式，实际托管能力由公共安装器验证。
    def _validate_package(self, prepared, plugin_id, asset):
        if prepared.plugin_id != plugin_id or prepared.version != asset["version"]:
            raise GitHubSourceError("package_identity_mismatch")
        if asset["target_tag"] not in self._target_tags:
            raise GitHubSourceError("payload_build_required")
        runtime = prepared.descriptor["runtime"]
        managed = runtime.get("environment")
        if managed is not None:
            if not (prepared.package_dir / managed["code_root"]).is_dir():
                raise GitHubSourceError("environment_code_missing")
            return
        rows = [
            row
            for row in runtime.get("payloads", [])
            if row["tag"] == asset["target_tag"]
        ]
        if len(rows) != 1:
            raise GitHubSourceError("payload_build_required", "平台 payload 未声明")
        payload = prepared.package_dir / rows[0]["root"]
        try:
            payload_digest(payload)
            with (payload / "inventory.json").open("rb") as stream:
                inventory = _json(stream.read(MAX_METADATA_BYTES + 1))
            if (
                not inventory.get("files")
                or not (payload / "runtime.env.json").is_file()
            ):
                raise ValueError("payload incomplete")
            with (payload / "runtime.env.json").open("rb") as stream:
                environment = _json(stream.read(MAX_METADATA_BYTES + 1))
            if (
                not isinstance(environment, dict)
                or environment.get("schema_version") != 1
                or not isinstance(environment.get("dll_dirs", []), list)
            ):
                raise ValueError("payload environment invalid")
            module = runtime["entry_point"]["value"].split(":")[0].replace(".", "/")
            site = payload / "site-packages"
            candidates = [site / (module + ".py"), site / module / "__init__.py"]
            parent, name = (site / module).parent, (site / module).name
            candidates.extend(parent.glob(name + ".*.pyd"))
            candidates.extend(parent.glob(name + ".*.so"))
            if not any(path.is_file() for path in candidates):
                raise ValueError("payload entry module missing")
        except (OSError, ValueError) as error:
            raise GitHubSourceError(
                "payload_build_required", "完整依赖库存缺失或不一致"
            ) from error

    @contextmanager
    def fetch(
        self, repo, ref, plugin_id, asset_name, *, preview=None, expected_sha256=None
    ):
        # 安装前重新读取 Release，不信任 inspect 旧列表或前端传来的地址。
        if ref is None:
            raise GitHubSourceError("invalid_ref")
        inspected = self.inspect(repo, ref, plugin_id)
        matches = [
            asset for asset in inspected["assets"] if asset["name"] == asset_name
        ]
        if len(matches) != 1:
            reason = inspected.get("error", "asset_not_in_release")
            raise GitHubSourceError(reason, "请选择当前 Release 的平台 SDK3 ZIP")
        asset = matches[0]
        if preview is not None and asset["preview"] != preview:
            raise GitHubSourceError("release_preview_changed")
        if Path(tempfile.gettempdir()).resolve().is_relative_to(self.data_dir):
            raise GitHubSourceError("download_temp_unavailable")
        with tempfile.TemporaryDirectory(prefix="ohmymeme-github-") as temporary:
            package = Path(temporary) / "extension.zip"
            digest = hashlib.sha256()
            size = 0
            try:
                with self._open(asset["url"]) as response, package.open("wb") as output:
                    for chunk in self._chunks(
                        response, asset["url"], MAX_DOWNLOAD_BYTES
                    ):
                        output.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                observed = digest.hexdigest()
                if size != asset["size"]:
                    raise GitHubSourceError("asset_size_mismatch")
                if asset["digest"] and observed != asset["digest"][7:].lower():
                    raise GitHubSourceError("asset_digest_mismatch")
                if expected_sha256 is not None and observed != expected_sha256:
                    raise GitHubSourceError("asset_digest_mismatch")
                try:
                    with self._packages.prepare_zip(package) as prepared:
                        self._validate_package(prepared, plugin_id, asset)
                        metadata = {
                            **inspected["source"],
                            "asset_name": asset["name"],
                            "plugin_id": plugin_id,
                            "version": prepared.version,
                            "target_tag": asset["target_tag"],
                            "observed_sha256": observed,
                            "github_digest": asset["digest"],
                            "digest_verified": asset["digest"] is not None,
                            "release_verified": False,
                        }
                except (ValueError, OSError, zipfile.BadZipFile) as error:
                    if isinstance(error, GitHubSourceError):
                        raise
                    raise GitHubSourceError(
                        "payload_build_required", "不是有效的 SDK3 平台 ZIP"
                    ) from error
            except (OSError, http.client.HTTPException) as error:
                raise GitHubSourceError("github_download_failed") from error
            yield FetchedPackage(package, metadata)
