"""Enforce the source package layout and dependency direction rules."""

import ast
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
PACKAGE = SRC / "ohmymeme"
PLUGINS = ROOT / "plugins"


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
                modules.update(
                    f"{name}.{alias.name}" for alias in node.names if alias.name != "*"
                )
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
        if any(
            module == prefix or module.startswith(prefix + ".") for prefix in prefixes
        )
    }


def _assert_boundary(
    paths: Iterable[Path],
    forbidden: Iterable[str],
    root: Path = SRC,
) -> None:
    # 不允许保留跨层依赖基线。
    found = _violations(paths, forbidden, root)
    assert not found, "跨层依赖：\n" + "\n".join(
        f"{path} -> {module}" for path, module in sorted(found)
    )


def _files_in(package: str) -> list[Path]:
    # 枚举宿主包内某个相对目录下的 Python 文件
    return _python_files(PACKAGE / package)


def test_import_inspector_resolves_from_import_and_relative_submodules(
    tmp_path: Path,
) -> None:
    root = tmp_path / "src"
    package = root / "ohmymeme" / "application"
    package.mkdir(parents=True)
    module = package / "example.py"
    _ = module.write_text(
        "from ohmymeme import adapters\nfrom .. import presentation\n"
        + "import ohmymeme.composition.cli\n",
        encoding="utf-8",
    )
    imports = _imported_modules(module, root)
    assert {
        "ohmymeme.adapters",
        "ohmymeme.presentation",
        "ohmymeme.composition.cli",
    } <= imports


def test_business_python_lives_only_in_ohmymeme() -> None:
    """Given the source tree, only the business package contains Python modules."""
    source_python = _python_files(SRC)
    assert all(path.is_relative_to(PACKAGE) for path in source_python)
    assert not [path for path in SRC.glob("*.py")]


def test_all_six_layers_exist_and_contain_python() -> None:
    for layer in (
        "composition",
        "presentation",
        "adapters",
        "application",
        "ports",
        "domain",
    ):
        assert (PACKAGE / layer / "__init__.py").is_file(), layer
        assert _files_in(layer), layer


def test_src_imports_are_removed() -> None:
    """Given business modules, imports use ohmymeme rather than the old src path."""
    offenders = {
        _relative(path): module
        for path in _python_files(PACKAGE)
        for module in _imported_modules(path)
        if module == "src" or module.startswith("src.")
    }
    assert not offenders


def test_application_modules_stay_off_outer_adapters() -> None:
    """应用层只依赖应用自身及内部端口/领域。"""
    _assert_boundary(
        _files_in("application"),
        (
            "ohmymeme.adapters",
            "ohmymeme.presentation",
            "ohmymeme.composition",
            "ohmymeme.app",
            "ohmymeme.core",
        ),
    )


def test_adapters_and_presentation_are_independent() -> None:
    _assert_boundary(
        _files_in("adapters"),
        (
            "ohmymeme.application",
            "ohmymeme.presentation",
            "ohmymeme.composition",
            "ohmymeme.app",
            "ohmymeme.core",
        ),
    )
    _assert_boundary(
        _files_in("presentation"),
        ("ohmymeme.adapters", "ohmymeme.composition", "ohmymeme.app", "ohmymeme.core"),
    )


def test_legacy_packages_are_removed_and_main_is_only_entrypoint() -> None:
    for name in ("app", "core", "services", "integrations"):
        assert not _files_in(name), name
    tree = ast.parse((PACKAGE / "__main__.py").read_text(encoding="utf-8"))
    assert len(tree.body) == 3
    assert isinstance(tree.body[1], ast.ImportFrom)
    assert tree.body[1].module == "composition.cli"
    assert tree.body[1].level == 1
    assert [(item.name, item.asname) for item in tree.body[1].names] == [("main", None)]
    assert isinstance(tree.body[2], ast.Expr)
    call = tree.body[2].value
    assert isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
    assert call.func.id == "main" and not call.args and not call.keywords


def test_manifest_usecase_uses_injected_files_not_direct_io() -> None:
    path = PACKAGE / "application" / "library" / "manifest.py"
    imports = _imported_modules(path)
    assert not any(
        module.startswith(("ohmymeme.adapters", "ohmymeme.core", "pathlib"))
        for module in imports
    )
    tree = ast.parse(path.read_text(encoding="utf-8"))
    forbidden = {"open", "exists", "stat", "read_bytes", "write_bytes", "replace"}
    assert not [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            isinstance(node.func, ast.Name)
            and node.func.id in forbidden
            or isinstance(node.func, ast.Attribute)
            and node.func.attr in forbidden
        )
    ]


def test_backup_usecase_does_not_perform_archive_or_filesystem_io() -> None:
    path = PACKAGE / "application" / "backup.py"
    modules = _imported_modules(path)
    assert not any(
        name.startswith(("zipfile", "PIL", "ohmymeme.adapters", "pathlib"))
        for name in modules
    )
    tree = ast.parse(path.read_text(encoding="utf-8"))
    forbidden = {
        "mkdir",
        "glob",
        "rglob",
        "unlink",
        "open",
        "read_bytes",
        "write_bytes",
    }
    assert not [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            isinstance(node.func, ast.Name)
            and node.func.id in forbidden
            or isinstance(node.func, ast.Attribute)
            and node.func.attr in forbidden
        )
    ]
    archive = PACKAGE / "adapters" / "filesystem" / "backup_archive.py"
    assert not any(
        name.startswith(("ohmymeme.application", "ohmymeme.app"))
        for name in _imported_modules(archive)
    )


def test_plugin_callbacks_use_injected_files() -> None:
    # 公共回调可协调文件能力，但实际 I/O 必须归注入端口。
    path = PACKAGE / "application/plugin/services/host.py"
    assert not _imported_modules(path).intersection(
        {"os", "tempfile", "pathlib", "hashlib", "json"}
    )
    tree = ast.parse(path.read_text(encoding="utf-8"))
    forbidden = {
        "open",
        "stat",
        "read_bytes",
        "write_bytes",
        "unlink",
        "mkstemp",
        "file_digest",
        "is_file",
        "mkdir",
    }
    assert not [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            isinstance(node.func, ast.Name)
            and node.func.id in forbidden
            or isinstance(node.func, ast.Attribute)
            and node.func.attr in forbidden
        )
    ]


def test_event_and_trigger_orchestration_does_not_execute_sql() -> None:
    # 存储事务由 SQLite 适配器承担，派发和调度只消费注入能力。
    paths = [
        PACKAGE / "application" / "plugin" / name
        for name in ("events.py", "triggers.py", "automation.py")
    ]
    paths.append(PACKAGE / "application" / "plugin" / "host.py")
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assert not [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"execute", "executemany", "executescript"}
        ], path


def test_ports_do_not_depend_on_concrete_adapters() -> None:
    """端口只依赖端口及领域层。"""
    _assert_boundary(
        _files_in("ports"),
        (
            "ohmymeme.application",
            "ohmymeme.adapters",
            "ohmymeme.presentation",
            "ohmymeme.composition",
            "ohmymeme.app",
            "ohmymeme.core",
        ),
    )


def test_sync_does_not_depend_on_business_implementations() -> None:
    """通用服务不得直接导入任何业务插件实现。"""
    offenders = [
        (_relative(path), module)
        for path in _files_in("application/sync")
        for module in _imported_modules(path)
        if module.startswith("ohmymeme_plugin_")
        and module != "ohmymeme_plugin_sdk"
        and not module.startswith("ohmymeme_plugin_sdk.")
    ]

    assert not offenders


def test_transport_protocol_has_no_runtime_owner_dependency() -> None:
    """纯 JSON 帧传输不导入宿主业务或运行时所有者。"""
    protocol = PACKAGE / "adapters" / "plugins" / "runtime" / "protocol.py"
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
