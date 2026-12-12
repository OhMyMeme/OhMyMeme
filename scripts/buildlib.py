#!/usr/bin/env python3
"""构建脚本共用辅助：超时、输出快照/清理、工具定位与版本读取。"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from contextlib import contextmanager
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
PACKAGE_DIR = SRC_DIR / "ohmymeme"
BUILD_DIR = PROJECT_ROOT / "dist"
APP_NAME = "OhMyMeme"

PYTHON = sys.executable
BUILD_TIMEOUT = 1800.0
_LANG_URL = (
    "https://raw.githubusercontent.com/jrsoftware/issrc/"
    "6ef32198ef1f7b7b375cd4b6b90896c2a58eb4c2/Files/Languages/ChineseSimplified.isl"
)
_LANG_SHA256 = "e0b0b350e2245f3c5e65586dfe43d574f6e7f06f2261149aba284954b3fc9a8d"


@contextmanager
def installer_script(iscc, content, output):
    # 缺少中文语言包时仅在本次构建目录内使用校验过的副本。
    reference = r"compiler:Languages\ChineseSimplified.isl"
    installed = Path(iscc).resolve().parent / "Languages" / "ChineseSimplified.isl"
    with tempfile.TemporaryDirectory(dir=output, prefix="inno-") as directory:
        script = Path(directory).resolve() / "windows.iss"
        if reference in content and not installed.is_file():
            cache = Path(output).resolve().parent / "cache" / "inno" / (_LANG_SHA256 + ".isl")
            if cache.is_file():
                data = cache.read_bytes()
            else:
                with urllib.request.urlopen(_LANG_URL, timeout=30) as response:
                    data = response.read(1024 * 1024)
            if hashlib.sha256(data).hexdigest() != _LANG_SHA256:
                raise ValueError("ChineseSimplified.isl SHA-256 mismatch")
            language = script.with_name(installed.name)
            language.write_bytes(data)
            if not cache.exists():
                cache.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(language, script.with_suffix(".tmp"))
                script.with_suffix(".tmp").replace(cache)
            content = content.replace(reference, str(language))
        script.write_text(content, encoding="utf-8-sig")
        yield script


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
