"""仓库布局与单一入口检查（W-C/W0/W8 门禁）。"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ROOT_FILES = {
    ".gitattributes",
    ".gitignore",
    ".gitmodules",
    ".npmrc",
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
    "plugin-repositories.md",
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
    ".plugin-qa",
    "node_modules",
    "dist",
    "build",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
}

# 生成物不入库：构建输出目录（含 src/webui/dist）、包元数据目录与字节码
ARTIFACT_DIR_NAMES = {"dist", "build", "__pycache__", ".pytest_cache"}
ARTIFACT_DIR_SUFFIX = ".egg-info"
ARTIFACT_FILE_SUFFIXES = (".pyc", ".pyo")

# 目录密度规则只覆盖宿主自有树；plugins/ 与 packages/ 是独立分发单元，
# 其内部布局由各包 pyproject 与描述符决定，宿主门禁不越界。
HOST_SCOPE = (
    "src/",
    "scripts/",
    "tests/",
    "tools/",
    "docs/",
    "schemas/",
    "resource/",
    ".github/",
)

# 结构性单文件目录：目录本身是契约（资源、schema、安装器、钩子），合并会打断引用
SINGLE_FILE_DIRS_ALLOWED = {
    "schemas/bridge",
    "resource",
    "tests/fixtures",
    "scripts/hooks",
    "scripts/installer",
    "docs/adr",
    "plugins/tools/payload",
}

# 基线：W2 分层迁移完成前仍只有一个文件的目录，只减不增；
# 迁移时并入上级目录并从本集合删除，不允许新增条目。
SINGLE_FILE_DIRS_BASELINE = {
    "scripts/nuitka",
    "src/ohmymeme/presentation/frontend/main/features/imports",
    "src/ohmymeme/presentation/frontend/main/features/sync",
    "src/ohmymeme/presentation/frontend/main/features/tags",
    "src/ohmymeme/presentation/frontend/main/features/updates",
    "src/ohmymeme/presentation/frontend/main/shared/generated",
    "src/ohmymeme/presentation/frontend/settings-vue/features/about",
    "src/ohmymeme/presentation/frontend/settings-vue/features/backup",
    "src/ohmymeme/presentation/frontend/settings-vue/features/base",
    "src/ohmymeme/presentation/frontend/settings-vue/features/danger",
    "src/ohmymeme/presentation/frontend/settings-vue/features/import",
    "src/ohmymeme/presentation/frontend/settings-vue/features/logs",
    "src/ohmymeme/presentation/frontend/settings-vue/features/network",
    "tests/adapters/filesystem",
    "tests/adapters/importers",
    "tests/bootstrap",
    "tests/recovery",
    "tests/services",
    "tools",
}


# 只有 __init__.py 的目录：命名空间容器，内容都在子包中
INIT_ONLY_DIRS_ALLOWED = {
    "src/ohmymeme/integrations",
    "src/ohmymeme/presentation",
}


def _host_files(files: list[str]) -> list[str]:
    """筛出宿主自有树中的跟踪文件。"""
    return [path for path in files if path.startswith(HOST_SCOPE)]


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


def check_build_artifacts(files: list[str]) -> list[str]:
    """拦截被 git 跟踪的构建产物、包元数据与字节码。"""
    problems = []
    for path in files:
        parts = path.split("/")
        artifact_dir = next(
            (
                "/".join(parts[: index + 1])
                for index, part in enumerate(parts[:-1])
                if part in ARTIFACT_DIR_NAMES or part.endswith(ARTIFACT_DIR_SUFFIX)
            ),
            None,
        )
        if artifact_dir:
            problems.append(f"跟踪的构建产物: {path}（位于 {artifact_dir}/）")
        elif path.endswith(ARTIFACT_FILE_SUFFIXES):
            problems.append(f"跟踪的构建产物: {path}")
    return problems


def _dir_files(files: list[str]) -> dict[str, list[str]]:
    """按目录聚合跟踪文件。"""
    by_dir: dict[str, list[str]] = {}
    for path in files:
        parent = str(Path(path).parent).replace("\\", "/")
        by_dir.setdefault(parent, []).append(path)
    return by_dir


def check_single_file_dirs(files: list[str]) -> list[str]:
    """拒绝只含一个文件且没有子目录的宿主目录（白名单与基线除外）。"""
    host_files = _host_files(files)
    problems = []
    for directory, entries in sorted(_dir_files(host_files).items()):
        if directory == "." or len(entries) != 1:
            continue
        prefix = f"{directory}/"
        if any(
            path.startswith(prefix) and "/" in path[len(prefix) :]
            for path in host_files
        ):
            continue
        if directory in SINGLE_FILE_DIRS_ALLOWED or any(
            directory.startswith(f"{allowed}/") for allowed in SINGLE_FILE_DIRS_ALLOWED
        ):
            continue
        if directory in SINGLE_FILE_DIRS_BASELINE:
            continue
        problems.append(f"单文件目录: {directory}（仅 {entries[0].split('/')[-1]}）")
    return problems


def check_init_only_dirs(files: list[str]) -> list[str]:
    """拒绝自身文件只有 __init__.py 的宿主目录（命名空间白名单除外）。"""
    problems = []
    for directory, entries in sorted(_dir_files(_host_files(files)).items()):
        if directory == ".":
            continue
        if any(Path(path).name != "__init__.py" for path in entries):
            continue
        if directory in INIT_ONLY_DIRS_ALLOWED:
            continue
        problems.append(f"只有 __init__.py 的目录: {directory}")
    return problems


def main() -> int:
    files = tracked_files()
    problems = (
        check_root(files)
        + check_docs(files)
        + check_empty_dirs()
        + check_build_artifacts(files)
        + check_single_file_dirs(files)
        + check_init_only_dirs(files)
    )
    if problems:
        print("repo_lint 失败：")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"repo_lint 通过（{len(files)} 个跟踪文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
