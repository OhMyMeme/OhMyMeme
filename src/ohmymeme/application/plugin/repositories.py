import platform
import threading
import time
from contextlib import contextmanager
from uuid import uuid4

from ohmymeme_plugin_sdk.descriptor import host_api_matches

from ohmymeme.domain.errors import GitHubSourceError
from ohmymeme.domain.plugin_repository import (
    distribution_platform,
    fingerprint,
    repository_slug,
    repository_url,
    validate_repository_index,
)

INDEX_TTL = 15 * 60
INDEX_MAX_AGE = 7 * 86400


class PluginRepositories:
    # 从用户选择的索引发现平台包，复用 Release 和本地 ZIP 安装器。
    def __init__(self, store, installer):
        self.store = store
        self.installer = installer
        self._index_locks = tuple(threading.Lock() for _ in range(16))

    # 管理界面只能看到是否已配置。
    def token_status(self):
        return {"ok": True, "configured": self.store.token_configured()}

    # 凭据修改不触发网络访问。
    def update_token(self, token):
        self.store.set_token(token)
        return self.token_status()

    def _source(self, tags=()):
        # 索引读取无需附件标签，Release 复核使用当前独立运行时的标签。
        return self.installer.github_source_factory(
            self.installer.config.data_dir, tags
        )

    def _runtime_target(self):
        # 保留索引浏览能力，按条目报告独立运行时不可用的原因。
        try:
            return self.installer.repository_runtime_tags(), ""
        except (ValueError, OSError) as error:
            missing = getattr(error, "reason", None) == "runtime_missing"
            return (), "runtime_missing" if missing else "runtime_invalid"

    def list(self):
        # 管理列表读取持久来源。
        return {"repositories": self.store.list()}

    @staticmethod
    def _index(source, url):
        return PluginRepositories._check_versions(source.read_index(url))

    @staticmethod
    def _check_versions(index):
        # SDK 版本比较器同时验证索引兼容范围及插件版本。
        try:
            for plugin in index["plugins"]:
                host_api_matches(plugin["engine"])
                version = plugin["version"]
                host_api_matches(f"=={version}", version)
        except ValueError as error:
            raise GitHubSourceError("invalid_repository_index") from error
        return index

    @staticmethod
    def _repository(rows, repository_id):
        # 固定按 ID 选择，避免跨仓库合并同名插件。
        row = next((row for row in rows if row["id"] == repository_id), None)
        if row is None:
            raise GitHubSourceError("repository_not_found")
        return row

    def _project(self, index, tags, runtime_issue):
        # 只向界面投影当前平台的附件，保留不兼容条目和原因。
        platform_tag = distribution_platform(platform.system(), platform.machine())
        plugins = []
        for item in index["plugins"]:
            assets = {asset["tag"]: asset for asset in item["assets"]}
            asset = next((assets[tag] for tag in tags if tag in assets), None)
            reason = ""
            if not host_api_matches(item["engine"]):
                reason = "incompatible_host"
            elif asset is None:
                has_platform = "py3-none-any" in assets or any(
                    platform_tag in tag.rsplit("-", 1)[1].split(".") for tag in assets
                )
                if has_platform:
                    reason = runtime_issue or "repository_python_abi_mismatch"
                else:
                    reason = "repository_platform_unavailable"
            plugins.append(
                {
                    **{key: value for key, value in item.items() if key != "assets"},
                    "compatible": not reason,
                    "reason": reason,
                    "asset": (
                        {key: asset[key] for key in ("tag", "ref", "name")}
                        if asset
                        else None
                    ),
                }
            )
        return plugins

    def preview(self, url):
        # 预览绑定索引和持久仓库列表，编辑并发时要求重新预览。
        url = repository_url(url)
        rows = self.store.list()
        index = self._index(self._source(), url)
        existing = next(
            (row for row in rows if row["url"].casefold() == url.casefold()), None
        )
        row = {
            "id": existing["id"] if existing else "",
            "url": url,
            "name": index["repository"]["name"],
            "builtin": existing["builtin"] if existing else False,
        }
        return {
            "repository": row,
            "plugins": self._project(index, *self._runtime_target()),
            "preview": fingerprint(url.casefold(), rows, index),
        }

    def save(self, url, preview, repository_id=None):
        # 网络请求完成后才锁定并发布仓库状态。
        url = repository_url(url)
        index = self._index(self._source(), url)
        with self.store.locked() as rows:
            if preview != fingerprint(url.casefold(), rows, index):
                raise GitHubSourceError("repository_preview_changed")
            if repository_id is not None:
                existing = self._repository(rows, repository_id)
                if existing["builtin"]:
                    raise GitHubSourceError("builtin_repository")
            if any(
                row["url"].casefold() == url.casefold() and row["id"] != repository_id
                for row in rows
            ):
                raise GitHubSourceError("duplicate_repository")
            row = {
                "id": repository_id or uuid4().hex,
                "url": url,
                "name": index["repository"]["name"],
                "builtin": False,
            }
            if repository_id is None:
                rows.append(row)
            else:
                rows[rows.index(existing)] = row
            self.store.write(rows)
            return {"repository": row}

    def remove(self, repository_id):
        # 删除来源只写来源状态，既有插件的安装记录独立保存。
        with self.store.locked() as rows:
            row = self._repository(rows, repository_id)
            if row["builtin"]:
                raise GitHubSourceError("builtin_repository")
            rows.remove(row)
            self.store.write(rows)

    # 仅浏览使用缓存，预览、保存来源和安装继续独立复核在线索引。
    def _browse(self, url, scope, force):
        cached = self.store.cached_index(url, scope)
        now = int(time.time())
        previous = None
        if cached:
            fetched = cached.get("fetched_at")
            if type(fetched) is int and 0 <= now - fetched <= INDEX_MAX_AGE:
                try:
                    previous = self._check_versions(
                        validate_repository_index(cached.get("index"), url)
                    )
                except (ValueError, TypeError, RecursionError):
                    pass
                if previous and not force and now - fetched < INDEX_TTL:
                    return previous, {"state": "fresh", "fetched_at": fetched}
        try:
            index = self._index(self._source(), url)
        except GitHubSourceError as error:
            if not previous or error.reason not in {
                "github_rate_limited",
                "github_request_failed",
            }:
                raise
            notice = {"state": "stale", "fetched_at": fetched, "reason": error.reason}
            if getattr(error, "retry_at", None):
                notice["retry_at"] = error.retry_at
            return previous, notice
        if scope == self.store.access_scope():
            self.store.cache_index(url, scope, index, int(time.time()))
        return index, None

    def discover(self, repository_id, force=False):
        # 同来源的并发读取共用一次成功刷新，平台资格始终重新计算。
        row = self._repository(self.store.list(), repository_id)
        url = row["url"]
        with self._index_locks[hash(url.casefold()) % len(self._index_locks)]:
            scope = self.store.access_scope()
            index, cache = self._browse(url, scope, force)
            if scope != self.store.access_scope():
                raise GitHubSourceError("github_token_unavailable")
        return {
            "repository": {**row, "name": index["repository"]["name"]},
            "plugins": self._project(index, *self._runtime_target()),
            **({"cache": cache} if cache else {}),
        }

    def _selection(self, repository_id, plugin_id, version):
        # 复核仓库、版本、平台、Release 归属与本地活动版本。
        repository = self._repository(self.store.list(), repository_id)
        tags, runtime_issue = self._runtime_target()
        source = self._source(tags)
        index = self._index(source, repository["url"])
        plugin = next(
            (
                item
                for item in self._project(index, tags, runtime_issue)
                if item["id"] == plugin_id
            ),
            None,
        )
        if plugin is None or plugin["version"] != version:
            raise GitHubSourceError("repository_plugin_not_found")
        if not plugin["compatible"]:
            raise GitHubSourceError(plugin["reason"])
        selected = plugin["asset"]
        indexed = next(item for item in index["plugins"] if item["id"] == plugin_id)
        expected = next(
            asset for asset in indexed["assets"] if asset["tag"] == selected["tag"]
        )
        slug = repository_slug(repository["url"])
        release = source.inspect(slug, selected["ref"], plugin_id)
        asset = next(
            (asset for asset in release["assets"] if asset["name"] == selected["name"]),
            None,
        )
        if asset is None:
            raise GitHubSourceError(release.get("error", "asset_not_in_release"))
        digest = asset.get("digest")
        if digest and digest[7:].lower() != expected["sha256"]:
            raise GitHubSourceError("asset_digest_mismatch")
        installed = self.installer.installed_record(plugin_id)
        metadata = (installed or {}).get("source")
        same_source = (
            isinstance(metadata, dict)
            and metadata.get("kind") == "plugin-repository"
            and str(metadata.get("repository_url", "")).casefold()
            == repository["url"].casefold()
        )
        confirm_source = self.installer.requires_source_confirmation(
            installed, version, same_source
        )
        preview = fingerprint(repository, indexed, asset["preview"], installed)
        result = {
            "repository": repository,
            "plugin": plugin,
            "asset": {**selected, "size": asset["size"], "sha256": expected["sha256"]},
            "preview": preview,
            "requires_source_confirmation": confirm_source,
        }
        return result, repository, expected, asset, installed, source

    def inspect(self, repository_id, plugin_id, version):
        # 只返回预览证据，无需下载 ZIP。
        return self._selection(repository_id, plugin_id, version)[0]

    def install(self, repository_id, plugin_id, version, preview, confirm_source=False):
        # 下载和静态检查后，持久提交前重查本地仓库及活动版本。
        result, repository, expected, asset, installed, source = self._selection(
            repository_id, plugin_id, version
        )
        if result["preview"] != preview:
            raise GitHubSourceError("repository_preview_changed")
        if result["requires_source_confirmation"] and not confirm_source:
            raise GitHubSourceError("repository_source_confirmation_required")

        @contextmanager
        def guard():
            with self.store.locked() as rows:
                if repository not in rows:
                    raise GitHubSourceError("repository_preview_changed")
                yield

        def validate(prepared):
            if (
                prepared.plugin_id != plugin_id
                or prepared.version != version
                or prepared.descriptor["engines"]["host_api"]
                != result["plugin"]["engine"]
            ):
                raise GitHubSourceError("package_identity_mismatch")
            tags, runtime_issue = self._runtime_target()
            if expected["tag"] not in tags:
                raise GitHubSourceError(
                    runtime_issue or "repository_python_abi_mismatch"
                )

        with source.fetch(
            repository_slug(repository["url"]),
            expected["ref"],
            plugin_id,
            expected["name"],
            preview=asset["preview"],
            expected_sha256=expected["sha256"],
        ) as fetched:
            return self.installer.install_zip(
                fetched.package_file,
                source={
                    **fetched.metadata,
                    "kind": "plugin-repository",
                    "repository_id": repository_id,
                    "repository_url": repository["url"],
                    "index_sha256": expected["sha256"],
                },
                validate_prepared=validate,
                commit_guard=guard,
                expected_installation=self.installer.installation_expectation(
                    installed
                ),
                target_tag=expected["tag"],
            )
