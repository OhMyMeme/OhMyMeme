"""仓库布局与单一入口检查（W-C/W0 门禁）。"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ROOT_FILES = {
    ".gitattributes",
    ".gitignore",
    "AGENTS.md",
    "CHANGELOG.md",
    "LICENSE",
    "README.md",
    "mise.lock",
    "mise.toml",
    "package-lock.json",
    "package.json",
    "playwright.config.ts",
    "pyproject.toml",
    "tsconfig.json",
    "uv.lock",
    "vite.config.ts",
    "vite.settings.config.ts",
}

ROOT_DIRS = {
    ".github",
    "docs",
    "packages",
    "plugins",
    "resource",
    "schemas",
    "scripts",
    "src",
    "tests",
    "tools",
}

DOCS = {
    "architecture-redesign-2026-11.md",
    "errors.md",
    "plugin-neutral-host-implementation.md",
    "plugin-worker-protocol.md",
    "project-structure.md",
    "rollback.md",
    "wechat_keyfinder_protocol.md",
    "adr",
    "baseline.json",
}

FORBIDDEN_ROOT = {
    "Makefile",
    "environment.yml",
    "requirements.txt",
    "requirements-dev.txt",
    "setup.py",
}

IGNORED_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    "dist",
    "build",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
}


def tracked_files() -> list[str]:
    output = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return [line for line in output.splitlines() if line]


def check_root(files: list[str]) -> list[str]:
    problems = []
    for name in sorted({path.split("/")[0] for path in files}):
        target = ROOT / name
        if not target.exists():
            continue
        if target.is_dir():
            if name not in ROOT_DIRS:
                problems.append(f"未登记的根目录: {name}")
        elif name not in ROOT_FILES:
            problems.append(f"未登记的根文件: {name}")
    for name in FORBIDDEN_ROOT:
        if (ROOT / name).exists():
            problems.append(f"禁止的依赖/构建入口: {name}")
    return problems


def check_docs(files: list[str]) -> list[str]:
    problems = []
    for path in files:
        if not path.startswith("docs/"):
            continue
        parts = path.split("/")
        if len(parts) == 2 and parts[1] not in DOCS:
            problems.append(f"未登记的文档: {path}")
        elif len(parts) > 2 and parts[1] != "adr":
            problems.append(f"未登记的文档子目录: {path}")
    return problems


def check_empty_dirs() -> list[str]:
    problems = []
    for path in ROOT.rglob("*"):
        if not path.is_dir():
            continue
        if any(part in IGNORED_DIRS for part in path.relative_to(ROOT).parts):
            continue
        if not any(path.iterdir()):
            problems.append(f"空目录: {path.relative_to(ROOT).as_posix()}")
    return problems


def main() -> int:
    files = tracked_files()
    problems = check_root(files) + check_docs(files) + check_empty_dirs()
    if problems:
        print("repo_lint 失败：")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"repo_lint 通过（{len(files)} 个跟踪文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
