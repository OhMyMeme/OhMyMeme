"""Todo 8 application boundary contracts."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src" / "ohmymeme"
PORTS = PACKAGE / "ports" / "desktop.py"
LIFECYCLE = PACKAGE / "application" / "lifecycle.py"
SERVICE_PORTS = PACKAGE / "ports" / "lifecycle.py"


def _imported_modules(path: Path) -> set[str]:
    # 收集 import 并把相对导入还原成绝对模块名
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    parts = list(path.relative_to(ROOT / "src").with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level == 0:
                name = node.module or ""
            else:
                package = parts if path.name == "__init__.py" else parts[:-1]
                drop = node.level - 1
                if drop:
                    package = (
                        package[: len(package) - drop] if drop <= len(package) else []
                    )
                base = ".".join(package)
                name = f"{base}.{node.module}" if node.module else base
            if name:
                modules.add(name)
                modules.update(
                    f"{name}.{alias.name}" for alias in node.names if alias.name != "*"
                )
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
    return modules


def test_lifecycle_services_depend_only_on_inner_domain_and_ports():
    # Given: the new lifecycle service boundary
    # When: its imports are inspected
    # Then: it cannot reverse-depend on app, adapters, or presentation
    forbidden = (
        "ohmymeme.app",
        "ohmymeme.integrations",
        "ohmymeme.adapters",
        "ohmymeme.presentation",
        "ohmymeme.composition",
        "ohmymeme.core",
    )
    offenders = [
        (path.relative_to(ROOT), module)
        for path in (LIFECYCLE, SERVICE_PORTS)
        for module in _imported_modules(path)
        if module.startswith(forbidden)
    ]

    assert not offenders


def test_application_ports_do_not_leak_legacy_config_or_adapters():
    # Given: the bootstrap-facing port definitions
    # When: their imports and syntax are inspected
    # Then: concrete persistence, platform, and presentation dependencies stay out
    forbidden = (
        "ohmymeme.core",
        "ohmymeme.app",
        "ohmymeme.application",
        "ohmymeme.composition",
        "ohmymeme.integrations",
        "ohmymeme.adapters",
        "ohmymeme.presentation",
    )
    modules = _imported_modules(PORTS)
    tree = ast.parse(PORTS.read_text(encoding="utf-8"), filename=str(PORTS))

    assert not [module for module in modules if module.startswith(forbidden)]
    assert "Protocol" in {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Dict)]


def test_lifecycle_service_uses_the_todo_seven_task_state_value():
    # Given: the lifecycle application service
    # When: its dependency boundary is inspected
    # Then: lifecycle state is represented by the pure Todo 7 domain value
    assert "ohmymeme.domain" in _imported_modules(LIFECYCLE)
