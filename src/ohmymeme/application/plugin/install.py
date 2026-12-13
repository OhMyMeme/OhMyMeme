import copy
from contextlib import contextmanager, nullcontext
from pathlib import Path
from threading import Lock
from uuid import uuid4

from ohmymeme_plugin_sdk.descriptor import host_api_matches

from ohmymeme.domain.errors import GitHubSourceError
from ohmymeme.domain.plugin_repository import OFFICIAL_URL, repository_slug

OFFICIAL_PLUGIN_REPOSITORY = repository_slug(OFFICIAL_URL)


def contained(root, value):
    # 只允许包内相对路径。
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        return None
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    result = (Path(root) / relative).resolve()
    return result if result.is_relative_to(Path(root).resolve()) else None


class PluginInstaller:
    # 安装先验证离线载荷或构建独立环境，再提交活动版本。
    def __init__(
        self,
        config,
        packages,
        runtime,
        change,
        permissions,
        github_source_factory,
        validate_payload,
        coordinator=None,
    ):
        self.config = config
        self.packages = packages
        self.runtime = runtime
        self.change = change
        self.permissions = permissions
        self.github_source_factory = github_source_factory
        self.validate_payload = validate_payload
        self.coordinator = coordinator
        self._environment_lock = Lock()
        self._environment_changes = set()

    @contextmanager
    def environment_change(self, plugin_id):
        # ZIP、按需安装、回滚和卸载共享插件级环境写入资格。
        with self._environment_lock:
            if plugin_id in self._environment_changes:
                raise ValueError("environment_busy")
            self._environment_changes.add(plugin_id)
        try:
            yield
        finally:
            with self._environment_lock:
                self._environment_changes.discard(plugin_id)

    def runtime_tags(self):
        # 不能使用宿主解释器推断目标 ABI。
        runtime = self.runtime()
        target = getattr(runtime, "target_tags", None)
        return target() if callable(target) else ("py3-none-any",)

    def repository_runtime_tags(self):
        # 仓库匹配要求运行时适配器明确提供可用的标签。
        runtime = self.runtime()
        target = getattr(runtime, "repository_target_tags", None)
        if not callable(target):
            target = getattr(runtime, "target_tags", None)
        tags = target() if callable(target) else ()
        if not tags:
            raise GitHubSourceError("runtime_missing")
        return tags

    def installed_record(self, plugin_id):
        # 旧 SDK 同样有活动安装记录，读取时无需解析描述符。
        return next(
            (row for row in self.packages.list() if row["id"] == plugin_id), None
        )

    @staticmethod
    def installation_expectation(record):
        # 事务内同时核对活动修订、来源与用于排序的版本。
        if record is None:
            return (None, None, None)
        return (record["active"], record.get("source"), record.get("version"))

    @staticmethod
    def requires_source_confirmation(installed, version, same_source):
        # 不可比较的旧版允许明确接管，可比较的版本始终要求升级。
        if installed is None:
            return False
        try:
            host_api_matches(f"=={version}", version)
        except ValueError as error:
            raise GitHubSourceError("repository_version_not_newer") from error
        installed_version = installed.get("version")
        if not isinstance(installed_version, str):
            return True
        try:
            newer = host_api_matches(f"<{version}", installed_version)
        except ValueError:
            return True
        if not newer:
            raise GitHubSourceError("repository_version_not_newer")
        return not same_source

    def install_zip(
        self,
        path,
        source=None,
        *,
        cancelled=None,
        validate_prepared=None,
        commit_guard=nullcontext,
        expected_installation=None,
        target_tag=None,
    ):
        # 托管环境由显式运行时提供，离线载荷继续走库存校验。
        with self.packages.prepare_zip(path) as prepared:
            if cancelled is not None and cancelled():
                raise ValueError("cancelled")
            if validate_prepared is not None:
                validate_prepared(prepared)
            runtime = prepared.descriptor["runtime"]
            rows = runtime.get("payloads", [])
            tags = self.runtime_tags()
            if target_tag is not None:
                tags = (target_tag,) if target_tag in tags else ()
            selected = next(
                (row for tag in tags for row in rows if row["tag"] == tag),
                None,
            )
            managed = runtime.get("environment")
            if managed is None:
                if selected is None:
                    raise ValueError("payload_build_required")
                payload = contained(prepared.package_dir, selected["root"])
                if payload is None or not (payload / "site-packages").is_dir():
                    raise ValueError("payload_build_required")
                self.validate_payload(payload)
            elif not tags:
                raise ValueError("environment_platform_unsupported")
            self.permissions.authorize(
                prepared.plugin_id, prepared.revision, prepared.descriptor
            )
            metadata = (
                {"kind": "local-zip"} if source is None else copy.deepcopy(source)
            )

            def install(operation=None):
                def stopped():
                    return (cancelled is not None and cancelled()) or (
                        operation is not None and operation.cancel_requested
                    )

                candidate = self._initial_environment(
                    prepared, managed, stopped, operation
                )
                with self.environment_change(prepared.plugin_id), candidate as base:
                    with (
                        commit_guard(),
                        self._installation_change(
                            prepared.plugin_id, expected_installation
                        ),
                    ):
                        if stopped():
                            raise ValueError("cancelled")
                        return self._commit(
                            prepared, metadata, expected_installation, base
                        )

            if managed is None or self.coordinator is None:
                return install()
            return self._run_initial_install(prepared.plugin_id, install)

    # 初装同样登记独立安装任务，ZIP 调用方仍收到原有响应。
    def _run_initial_install(self, plugin_id, install):
        task_id = f"plugin:{plugin_id}:python-initial:{uuid4()}"
        outcome = {}

        def worker(operation):
            try:
                outcome["value"] = install(operation)
            except Exception as error:
                outcome["error"] = error
                if not operation.cancel_requested:
                    operation.fail(getattr(error, "reason", str(error)))

        self.coordinator.start(
            task_id, worker, group="python-environment:" + plugin_id, pin=True
        )
        try:
            snapshot = self.coordinator.wait(task_id, 1)
            while snapshot.inventory.threads:
                snapshot = self.coordinator.wait(task_id, 1)
            if "error" in outcome:
                raise outcome["error"]
            if snapshot.error:
                raise ValueError(snapshot.error)
            return outcome["value"]
        finally:
            self.coordinator.unpin(task_id)

    # 保持仓库安装的活动版本前置条件。
    @contextmanager
    def _installation_change(self, plugin_id, expected):
        # 先复核一次以避免排空期间已经失效的安装，持久层提交时再原子复核。
        if (
            expected is not None
            and self.installation_expectation(self.installed_record(plugin_id))
            != expected
        ):
            raise GitHubSourceError("repository_preview_changed")
        with self.change(plugin_id, "install"):
            yield

    # 本地 ZIP 继续使用既有安装接口，远端安装传入完整活动快照。
    def _commit(self, prepared, metadata, expected_installation, base):
        options = {}
        if expected_installation is not None:
            options["expected_installation"] = expected_installation
        if base is not None:
            options["environment_base"] = base
        return self.packages.commit(prepared, source=metadata, **options)

    @contextmanager
    def _initial_environment(self, prepared, managed, cancelled, operation):
        if managed is None:
            yield None
            return
        code = contained(prepared.package_dir, managed["code_root"])
        if code is None or not code.is_dir():
            raise ValueError("environment_code_missing")
        runtime = self.runtime()
        if runtime is None or not hasattr(runtime, "environments"):
            raise ValueError("environment_runtime_missing")
        environments = runtime.environments()
        plugin_id, revision = prepared.plugin_id, prepared.revision
        if self.packages.environment_base(plugin_id, revision) is not None:
            try:
                environments.active(plugin_id, revision)
            except ValueError as error:
                if getattr(error, "reason", None) != "environment_not_ready":
                    raise
            else:
                yield None
                return
        with environments.candidate(
            plugin_id,
            revision,
            prepared.package_dir,
            managed["requirements"],
            cancelled,
            operation=operation,
            initial=True,
        ) as (path, _):
            yield path.name

    def github(self, repo=None):
        # 官方插件入口仅接受插件发行仓库。
        if repo not in (None, "") and (
            not isinstance(repo, str)
            or repo.strip().casefold() != OFFICIAL_PLUGIN_REPOSITORY.casefold()
        ):
            raise GitHubSourceError("github_source_not_authorized")
        return self.github_source_factory(self.config.data_dir, self.runtime_tags())

    def inspect_github(self, repo, ref, plugin_id):
        # 仅显式请求访问发行源。
        source = self.github(repo)
        return source.inspect(
            OFFICIAL_PLUGIN_REPOSITORY, None if ref == "" else ref, plugin_id
        )

    def discover_github(self):
        # 按当前 sidecar 标签筛选独立插件仓库的最新稳定版。
        return self.github().discover(OFFICIAL_PLUGIN_REPOSITORY)

    def install_github(
        self, repo, ref, plugin_id, asset_name, *, preview=None, cancelled=None
    ):
        # 以预览时的具体 tag 重新核验，下载后再校验完整载荷。
        source = self.github(repo)
        installed = self.installed_record(plugin_id)
        with source.fetch(
            OFFICIAL_PLUGIN_REPOSITORY, ref, plugin_id, asset_name, preview=preview
        ) as fetched:
            metadata = (installed or {}).get("source")
            same_source = (
                isinstance(metadata, dict)
                and metadata.get("kind") == "github-release"
                and str(metadata.get("repo", "")).casefold()
                == OFFICIAL_PLUGIN_REPOSITORY.casefold()
            )
            if self.requires_source_confirmation(
                installed, fetched.metadata["version"], same_source
            ):
                raise GitHubSourceError("repository_source_confirmation_required")
            return self.install_zip(
                fetched.package_file,
                source=fetched.metadata,
                cancelled=cancelled,
                expected_installation=self.installation_expectation(installed),
                target_tag=fetched.metadata["target_tag"],
            )

    def uninstall(self, plugin_id):
        # 卸载不删除插件数据。
        with self.environment_change(plugin_id), self.change(plugin_id, "uninstall"):
            prepare = getattr(self.runtime(), "environment_removal", None)
            remove = prepare(plugin_id) if callable(prepare) else lambda: None
            result = self.packages.uninstall(plugin_id)
            remove()
            return result

    def activate(self, plugin_id, revision):
        # 切换前排空旧版本。
        with self.change(plugin_id, "activate"):
            return self.packages.activate(plugin_id, revision)
