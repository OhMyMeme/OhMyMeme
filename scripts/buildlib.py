#!/usr/bin/env python3
"""构建脚本共用辅助：超时、输出快照/清理、工具定位与版本读取。"""

import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
PACKAGE_DIR = SRC_DIR / "ohmymeme"
BUILD_DIR = PROJECT_ROOT / "dist"
APP_NAME = "OhMyMeme"

PYTHON = sys.executable
BUILD_TIMEOUT = 1800.0


def _configured_build_timeout():
    # Keep every external build process bounded by one environment setting.
    raw = os.environ.get("OHMYMEME_BUILD_TIMEOUT", "")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return BUILD_TIMEOUT
    return value if value > 0 else BUILD_TIMEOUT


BUILD_TIMEOUT = _configured_build_timeout()


def _run_bounded(command, **kwargs):
    # subprocess.run terminates and waits for the child when its timeout expires.
    try:
        return subprocess.run(command, timeout=BUILD_TIMEOUT, **kwargs)
    except subprocess.TimeoutExpired as error:
        print(
            "ERROR: build command timed out after %.3gs: %s" % (BUILD_TIMEOUT, command),
            file=sys.stderr,
        )
        raise SystemExit(124) from error


def _snapshot_path(path):
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return set()
    if path.is_dir() and not path.is_symlink():
        return {path, *path.rglob("*")}
    return {path}


def _remove_path(path):
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    except OSError:
        pass


def _cleanup_created_paths(snapshots):
    for root, before in snapshots:
        current = _snapshot_path(root)
        for path in sorted(
            current - before, key=lambda item: len(item.parts), reverse=True
        ):
            _remove_path(path)


@contextmanager
def _cleanup_owned_on_failure(paths):
    snapshots = tuple((Path(path), _snapshot_path(path)) for path in paths)
    completed = False
    try:
        yield
        completed = True
    finally:
        if not completed:
            _cleanup_created_paths(snapshots)


def get_version():
    init_py = PACKAGE_DIR / "__init__.py"
    m = re.search(r'__version__\s*=\s*"([^"]+)"', init_py.read_text(encoding="utf-8"))
    return m.group(1) if m else "0.1.0"


def find_iscc():
    paths = [
        os.environ.get("ISCC_DIR", ""),
        r"C:\Program Files\Inno Setup 7\ISCC.exe",
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        r"C:\Program Files\Inno Setup 6\ISCC.exe",
        r"C:\Program Files (x86)\Inno Setup 5\ISCC.exe",
        r"C:\Program Files\Inno Setup 5\ISCC.exe",
    ]
    for p in paths:
        if p and os.path.isfile(p):
            return p
    return None
