from .dependency_build import BuiltWheelSource
from .dependency_materializer import DependencyError, LocalWheelSource, materialize

BUNDLED_LABEL = "bundled"
BUILT_LABEL = "built"


# 记录来源是否真正交付过 wheel，供安装状态投影展示。
class _TrackedWheelSource:
    # 记录来源标签与是否真正交付过 wheel。
    def __init__(self, label, source):
        self.label = label
        self.source = source
        self.used = False

    # 转发取 wheel，成功返回后才标记本来源被使用。
    def fetch(self, filename, sha256, dest_dir, cancelled=None):
        path = self.source.fetch(filename, sha256, dest_dir, cancelled=cancelled)
        self.used = True
        return path


# 按运行时顺序选首个已声明的 payload 标签。
def _select_payload(descriptor, runtime_tags):
    rows = descriptor.get("runtime", {}).get("payloads", [])
    for tag in runtime_tags or ():
        for row in rows:
            if row.get("tag") == tag:
                return tag, row
    return None, None


# 仅接受描述符为当前标签声明的构建入口。
def _build_declared(dependencies, tag):
    rows = dependencies.get("build")
    if not isinstance(rows, list):
        return False
    return any(isinstance(row, dict) and row.get("tag") == tag for row in rows)


# 依赖来源按自带 wheel、额外来源的顺序排列并带使用标记。
def _dependency_sources(prepared, dependencies, sources_factory):
    sources = []
    bundled = dependencies.get("wheels")
    if isinstance(bundled, str):
        directory = prepared.package_dir / bundled
        if directory.is_dir():
            sources.append(
                _TrackedWheelSource(BUNDLED_LABEL, LocalWheelSource(directory))
            )
    extra = [] if sources_factory is None else sources_factory()
    for source in extra or []:
        if source is not None:
            sources.append(_TrackedWheelSource(type(source).__name__, source))
    return sources


# 仅在提供构建上下文且描述符为当前标签声明构建时追加构建来源。
def _build_source(prepared, dependencies, tag, build_context):
    if not isinstance(build_context, dict) or not _build_declared(dependencies, tag):
        return None
    keys = ("python_executable", "workspace_parent", "confirm")
    if any(key not in build_context for key in keys):
        return None
    rows = {}
    for row in dependencies.get("build") or []:
        if isinstance(row, dict) and isinstance(row.get("tag"), str):
            rows[row["tag"]] = row
    if tag not in rows:
        return None
    source = BuiltWheelSource(
        prepared.package_dir,
        rows,
        build_context["python_executable"],
        build_context["workspace_parent"],
        build_context["confirm"],
        tag,
    )
    return _TrackedWheelSource(BUILT_LABEL, source)


# 失败时按最深优先回收本次新建的空目录，暂存包不残留结构。
def _prune_empty(directories):
    for path in directories:
        try:
            path.rmdir()
        except OSError:
            break


# 在 commit 前把声明依赖物化进暂存包目录，并重算暂存指纹。
def prepare_dependencies(
    prepared, runtime_tags, sources_factory, cancelled=None, build_context=None
):
    descriptor = prepared.descriptor
    dependencies = descriptor.get("runtime", {}).get("dependencies")
    if not isinstance(dependencies, dict):
        return {"status": "not_required"}
    tag, selected = _select_payload(descriptor, runtime_tags)
    if selected is None:
        raise DependencyError("tag_mismatch", ",".join(runtime_tags or ()))
    target = prepared.package_dir / selected["root"]
    if target.exists() and (target / "inventory.json").is_file():
        return {"status": "not_required"}
    created = []
    probe = target.parent
    while probe != prepared.package_dir and not probe.exists():
        created.append(probe)
        probe = probe.parent
    sources = _dependency_sources(prepared, dependencies, sources_factory)
    built = _build_source(prepared, dependencies, tag, build_context)
    if built is not None:
        sources.append(built)
    lock_path = prepared.package_dir / dependencies["lock"]
    try:
        result = materialize(lock_path, tag, target, sources, cancelled)
    except DependencyError as error:
        _prune_empty(created)
        if (
            error.reason == "wheel_missing"
            and built is None
            and _build_declared(dependencies, tag)
        ):
            raise DependencyError("build_required", tag) from error
        raise
    except BaseException:
        _prune_empty(created)
        raise
    prepared.refresh()
    used = []
    for source in sources:
        if source.used and source.label not in used:
            used.append(source.label)
    return {
        "status": "installed",
        "tag": tag,
        "lock_sha256": result["lock_sha256"],
        "used": used,
    }
