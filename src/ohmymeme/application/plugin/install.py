import copy
from pathlib import Path

from ohmymeme import __repository__, __version__
from ohmymeme.domain.errors import GitHubSourceError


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
    # 安装只消费完整载荷，切换活动版本前静态校验。
    def __init__(
        self,
        config,
        packages,
        runtime,
        change,
        permissions,
        github_source_factory,
        validate_payload,
    ):
        self.config = config
        self.packages = packages
        self.runtime = runtime
        self.change = change
        self.permissions = permissions
        self.github_source_factory = github_source_factory
        self.validate_payload = validate_payload

    def runtime_tags(self):
        # 不能使用宿主解释器推断目标 ABI。
        runtime = self.runtime()
        target = getattr(runtime, "target_tags", None)
        return target() if callable(target) else ("py3-none-any",)

    def install_zip(self, path, source=None, *, cancelled=None):
        # 不在宿主安装依赖、联网探测镜像或执行构建脚本。
        with self.packages.prepare_zip(path) as prepared:
            if cancelled is not None and cancelled():
                raise ValueError("cancelled")
            rows = prepared.descriptor["runtime"]["payloads"]
            selected = next(
                (
                    row
                    for tag in self.runtime_tags()
                    for row in rows
                    if row["tag"] == tag
                ),
                None,
            )
            if selected is None:
                raise ValueError("payload_build_required")
            payload = contained(prepared.package_dir, selected["root"])
            if payload is None or not (payload / "site-packages").is_dir():
                raise ValueError("payload_build_required")
            self.validate_payload(payload)
            self.permissions.authorize(
                prepared.plugin_id, prepared.revision, prepared.descriptor
            )
            metadata = (
                {"kind": "local-zip"} if source is None else copy.deepcopy(source)
            )
            with self.change(prepared.plugin_id, "install"):
                return self.packages.commit(prepared, source=metadata)

    def github(self, repo, ref):
        # 保持现有发行仓库入口限制，不按插件 ID 判断来源。
        if repo is None or repo == "":
            repo = __repository__
        if (
            not isinstance(repo, str)
            or repo.strip().casefold() != __repository__.casefold()
        ):
            raise GitHubSourceError("github_source_not_authorized")
        if ref is None or ref == "":
            ref = __version__ if __version__ == "nightly" else "v" + __version__
        source = self.github_source_factory(self.config.data_dir, self.runtime_tags())
        return source, __repository__, ref

    def inspect_github(self, repo, ref, plugin_id):
        # 仅显式请求访问发行源。
        source, repo, ref = self.github(repo, ref)
        return source.inspect(repo, ref, plugin_id)

    def discover_github(self):
        # 发现由宿主发行身份和当前 sidecar 标签决定。
        source, repo, ref = self.github(None, None)
        return source.discover(repo, ref)

    def install_github(
        self, repo, ref, plugin_id, asset_name, *, preview=None, cancelled=None
    ):
        # 下载后通过同一完整载荷校验。
        source, repo, ref = self.github(repo, ref)
        with source.fetch(repo, ref, plugin_id, asset_name, preview=preview) as fetched:
            return self.install_zip(
                fetched.package_file, source=fetched.metadata, cancelled=cancelled
            )

    def uninstall(self, plugin_id):
        # 卸载不删除插件数据。
        with self.change(plugin_id, "uninstall"):
            return self.packages.uninstall(plugin_id)

    def activate(self, plugin_id, revision):
        # 切换前排空旧版本。
        with self.change(plugin_id, "activate"):
            return self.packages.activate(plugin_id, revision)
