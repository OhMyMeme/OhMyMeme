import ast
from pathlib import Path

DOMAIN = Path(__file__).resolve().parents[2] / "src" / "ohmymeme" / "domain"
PURE_IMPORTS = {
    "collections.abc",
    "dataclasses",
    "enum",
    "json",
    "math",
    "re",
    "types",
    "typing",
    "unicodedata",
}
FORBIDDEN_CALLS = {
    "open",
    "__import__",
    "eval",
    "exec",
    "compile",
    "getattr",
    "setattr",
    "delattr",
}
FORBIDDEN_METHODS = {
    "open",
    "read_text",
    "read_bytes",
    "write_text",
    "write_bytes",
    "is_file",
    "is_dir",
    "exists",
    "glob",
    "rglob",
    "iterdir",
    "unlink",
    "mkdir",
    "stat",
    "resolve",
}


def violations(source):
    # 只允许已知纯标准库和领域内导入，同时拦截动态导入及文件操作。
    result = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            result.extend(
                alias.name for alias in node.names if alias.name not in PURE_IMPORTS
            )
        elif isinstance(node, ast.ImportFrom):
            name = node.module or ""
            if node.level:
                if node.level != 1:
                    result.append("relative:" + name)
            elif not (
                name in PURE_IMPORTS
                or (
                    name == "hashlib"
                    and all(alias.name == "sha256" for alias in node.names)
                )
                or name == "ohmymeme.domain"
                or name.startswith("ohmymeme.domain.")
            ):
                result.append(name)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                result.append(node.func.id)
            elif (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in FORBIDDEN_METHODS
            ):
                result.append(node.func.attr)
    return result


def test_domain_has_no_io_or_external_imports():
    assert not {
        str(path): found
        for path in DOMAIN.rglob("*.py")
        if (found := violations(path.read_text(encoding="utf-8")))
    }


def test_purity_gate_rejects_io_dynamic_imports_and_external_dependencies():
    for source in (
        "from pathlib import Path\nPath('.').rglob('*')",
        "import os",
        "import requests",
        "__import__('os')",
        "open('x')",
        "from ..core import assets",
        "from hashlib import file_digest",
    ):
        assert violations(source)
