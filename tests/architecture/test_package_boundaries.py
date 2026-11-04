"""Enforce the source package layout and dependency direction rules."""

import ast
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
PACKAGE = SRC / "ohmymeme"
PLUGINS = ROOT / "plugins"

# 组合根允许知道最外层；其余应用模块不得直接引用适配器与表现层。
COMPOSITION_ROOT = {
    "src/ohmymeme/app/container.py",
    "src/ohmymeme/app/bootstrap.py",
}

# 现存越界：只能在修复时删除，不能新增。
APP_OUTER_BASELINE = frozenset(
    {
        ("src/ohmymeme/app/folder_watch.py", "ohmymeme.integrations.platform.fs_watch"),
    }
)

SERVICES_BASELINE = frozenset(
    {
        (
            "src/ohmymeme/services/sync/__init__.py",
            "ohmymeme.app.remote_mutation_errors",
        ),
        (
            "src/ohmymeme/services/sync/planning.py",
            "ohmymeme.app.manifest_service",
        ),
        (
            "src/ohmymeme/services/sync/service.py",
            "ohmymeme.app.manifest_service",
        ),
        (
            "src/ohmymeme/services/sync/service.py",
            "ohmymeme.app.operations",
        ),
        (
            "src/ohmymeme/services/sync/service.py",
            "ohmymeme.app.pull_commit_service",
        ),
        (
            "src/ohmymeme/services/sync/service.py",
            "ohmymeme.app.remote_mutation_coordinator",
        ),
        (
            "src/ohmymeme/services/sync/service.py",
            "ohmymeme.app.remote_mutation_errors",
        ),
    }
)

PORTS_BASELINE = frozenset(
    {
        (
            "src/ohmymeme/core/ports/sqlite.py",
            "ohmymeme.core.adapters.sqlite.repository",
        ),
    }
)


def _python_files(root: Path) -> list[Path]:
    # 递归枚举目录下的 Python 文件
    return sorted(root.rglob("*.py"))


def _module_name(path: Path, root: Path = SRC) -> str:
    # 文件路径转成以根目录为起点的点分模块名
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_from(path: Path, node: ast.ImportFrom, root: Path) -> str:
    # 相对导入还原为绝对模块名，避免 from ..app import x 绕过边界检查
    if node.level == 0:
        return node.module or ""
    package = _module_name(path, root)
    if path.name != "__init__.py":
        package = package.rsplit(".", 1)[0]
    parts = package.split(".") if package else []
    drop = node.level - 1
    if drop:
        parts = parts[: len(parts) - drop] if drop <= len(parts) else []
    base = ".".join(parts)
    if node.module:
        return f"{base}.{node.module}" if base else node.module
    return base


def _imported_modules(path: Path, root: Path = SRC) -> set[str]:
    # 收集文件里所有 import，相对导入按所在包解析
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            name = _resolve_from(path, node, root)
            if name:
                modules.add(name)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
    return modules


def _relative(path: Path) -> str:
    # 仓库相对 POSIX 路径，供基线稳定比对
    return path.relative_to(ROOT).as_posix()


def _violations(
    paths: Iterable[Path], forbidden: Iterable[str], root: Path = SRC
) -> set[tuple[str, str]]:
    # 返回命中禁用前缀的 (文件, 模块) 集合
    prefixes = tuple(forbidden)
    return {
        (_relative(path), module)
        for path in paths
        for module in _imported_modules(path, root)
        if module.startswith(prefixes)
    }


def _assert_boundary(
    paths: Iterable[Path],
    forbidden: Iterable[str],
    baseline: frozenset[tuple[str, str]] | None = None,
    root: Path = SRC,
) -> None:
    # 新越界必须失败；基线条目一旦消失也必须清理，保证门禁只收紧
    found = _violations(paths, forbidden, root)
    known = baseline or frozenset()
    unexpected = sorted(found - set(known))
    stale = sorted(set(known) - found)
    assert not unexpected, "新增跨层依赖：\n" + "\n".join(
        f"{path} -> {module}" for path, module in unexpected
    )
    assert not stale, "基线条目已不再越界，请从基线删除：\n" + "\n".join(
        f"{path} -> {module}" for path, module in stale
    )


def _files_in(package: str) -> list[Path]:
    # 枚举宿主包内某个相对目录下的 Python 文件
    return _python_files(PACKAGE / package)


def _not_composition_root(path: Path) -> bool:
    # 组合根单独放行，其余应用模块受同一方向约束
    return _relative(path) not in COMPOSITION_ROOT


def test_business_python_lives_only_in_ohmymeme() -> None:
    """Given the source tree, only the business package contains Python modules."""
    source_python = _python_files(SRC)
    assert all(path.is_relative_to(PACKAGE) for path in source_python)
    assert not [path for path in SRC.glob("*.py")]


def test_src_imports_are_removed() -> None:
    """Given business modules, imports use ohmymeme rather than the old src path."""
    offenders = {
        _relative(path): module
        for path in _python_files(PACKAGE)
        for module in _imported_modules(path)
        if module == "src" or module.startswith("src.")
    }
    assert not offenders


def test_core_does_not_depend_on_outer_layers() -> None:
    """Given core modules, they do not depend on outer layers."""
    _assert_boundary(
        _files_in("core"),
        (
            "ohmymeme.app",
            "ohmymeme.services",
            "ohmymeme.integrations",
            "ohmymeme.presentation",
        ),
    )


def test_integrations_do_not_depend_on_presentation() -> None:
    """Given integration adapters, they do not import presentation code."""
    _assert_boundary(_files_in("integrations"), ("ohmymeme.presentation",))


def test_application_modules_stay_off_outer_adapters() -> None:
    """Given application modules, only the composition root may reach outward."""
    paths = [path for path in _files_in("app") if _not_composition_root(path)]
    _assert_boundary(
        paths,
        ("ohmymeme.presentation", "ohmymeme.integrations"),
        baseline=APP_OUTER_BASELINE,
    )


def test_services_do_not_depend_on_application_or_presentation() -> None:
    """Given general services, they do not orchestrate layers above them."""
    _assert_boundary(
        _files_in("services"),
        ("ohmymeme.app", "ohmymeme.presentation"),
        baseline=SERVICES_BASELINE,
    )


def test_ports_do_not_depend_on_concrete_adapters() -> None:
    """Given port definitions, concrete persistence stays outside."""
    _assert_boundary(
        _files_in("core/ports"),
        ("ohmymeme.core.adapters", "ohmymeme.core.database"),
        baseline=PORTS_BASELINE,
    )


def test_sync_does_not_depend_on_business_implementations() -> None:
    """通用服务不得直接导入任何业务插件实现。"""
    offenders = [
        (_relative(path), module)
        for path in _files_in("services/sync")
        for module in _imported_modules(path)
        if module.startswith("ohmymeme_plugin_")
        and module != "ohmymeme_plugin_sdk"
        and not module.startswith("ohmymeme_plugin_sdk.")
    ]

    assert not offenders


def test_transport_protocol_has_no_runtime_owner_dependency() -> None:
    """纯 JSON 帧传输不导入宿主业务或运行时所有者。"""
    protocol = PACKAGE / "core" / "plugins" / "runtime" / "protocol.py"
    imported = _imported_modules(protocol)
    assert not any(
        name.startswith(("ohmymeme.app", "ohmymeme.services")) for name in imported
    )


def test_plugin_packages_do_not_import_host_or_sibling_plugins() -> None:
    """Given plugin packages, each depends only on the SDK and itself."""
    failures: list[tuple[str, str]] = []
    for src in sorted(PLUGINS.glob("*/src")):
        own = next(
            (
                entry.name
                for entry in src.iterdir()
                if entry.is_dir()
                and entry.name.startswith("ohmymeme_plugin_")
                and not entry.name.endswith(".egg-info")
            ),
            None,
        )
        if own is None:
            continue
        for path in _python_files(src / own):
            for module in sorted(_imported_modules(path, root=src)):
                if module == "ohmymeme" or module.startswith("ohmymeme."):
                    failures.append((_relative(path), module))
                elif (
                    module.startswith("ohmymeme_plugin_")
                    and module != "ohmymeme_plugin_sdk"
                    and not module.startswith("ohmymeme_plugin_sdk.")
                    and module != own
                    and not module.startswith(f"{own}.")
                ):
                    failures.append((_relative(path), module))

    assert not failures
