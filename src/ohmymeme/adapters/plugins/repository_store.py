import json
import re
from contextlib import contextmanager
from pathlib import Path

from ohmymeme.adapters.config_store import locked_file
from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.domain.errors import GitHubSourceError
from ohmymeme.domain.plugin_repository import OFFICIAL_URL, repository_url


class PluginRepositoryStore:
    # 独立保存自定义来源，随应用数据目录跨进程锁定。
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "plugin-repositories.json"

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
