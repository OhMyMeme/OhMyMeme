#!/usr/bin/env python3
"""
OhMyMeme build script (PyInstaller)
Deps: pip install pyinstaller
Windows extra: InnoSetup 6/7 (ISCC.exe) — to create installer

Usage:
    python scripts/build.py                  # build + installer (auto-detect)
    python scripts/build.py --windows        # Windows target
    python scripts/build.py --linux          # Linux target
    python scripts/build.py --macos          # macOS target (.app + .dmg, arch auto-detect)
    python scripts/build.py --macos --arch x86_64  # macOS Intel build
    python scripts/build.py --installer-only # installer only (assumes already built)
    python scripts/build.py --build-only     # build only, skip installer
    python scripts/build.py --package deb    # Linux package type: all|appimage|deb|rpm
    python scripts/build.py --lang en        # force English output
    python scripts/build.py --worker-runtime <locked-runtime-dir>
    python scripts/build.py --tag release-1.2.3
"""

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from xml.dom import minidom

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.buildlib import (  # noqa: E402
    APP_NAME,
    BUILD_DIR,
    PACKAGE_DIR,
    PROJECT_ROOT,
    PYTHON,
    SRC_DIR,
    _cleanup_owned_on_failure,
    _run_bounded,
    find_iscc,
    get_version,
    installer_script,
)
from scripts.worker_runtime_input import (  # noqa: E402
    configured_runtime,
    validate_build_runtime,
)

IS_WINDOWS = platform.system() == "Windows"


def _compiler_cleanup_paths():
    return (
        BUILD_DIR,
        PROJECT_ROOT / "build",
        PROJECT_ROOT / (APP_NAME + ".spec"),
        PROJECT_ROOT / (APP_NAME + ".build"),
        PROJECT_ROOT / (APP_NAME + ".dist"),
    )


# --- i18n ---
_MSGS = {
    "pyinstaller_not_found": {
        "zh": "错误: 未找到 PyInstaller，请执行 pip install pyinstaller",
        "en": "ERROR: PyInstaller not found, run: pip install pyinstaller",
    },
    "running": {"zh": "运行:", "en": "Running:"},
    "build_failed": {"zh": "PyInstaller 打包失败 (code=%d)", "en": "PyInstaller build failed (code=%d)"},
    "build_done": {"zh": "打包完成:", "en": "Build done:"},
    "vue_build_failed": {"zh": "Vue 前端构建失败，请检查 node/npm 环境", "en": "Vue frontend build failed, check node/npm environment"},
    "skip_installer": {"zh": "跳过安装包制作（非 Windows 平台）", "en": "Skipping installer (non-Windows target)"},
    "iscc_not_found": {"zh": "警告: 未找到 ISCC.exe（InnoSetup），跳过安装包制作", "en": "WARNING: ISCC.exe (InnoSetup) not found, skipping installer"},
    "outdir_not_found": {"zh": "错误: 未找到输出目录:", "en": "ERROR: output directory not found:"},
    "run_build_first": {"zh": "请先执行 PyInstaller 构建", "en": "Run PyInstaller build first"},
    "iss_not_found": {"zh": "错误: InnoSetup 脚本不存在:", "en": "ERROR: InnoSetup script not found:"},
    "building_installer": {"zh": "制作安装包...", "en": "Building installer..."},
    "installer_done": {"zh": "安装包制作完成:", "en": "Installer created:"},
    "installer_not_found": {"zh": "安装包制作完成，未找到预期文件:", "en": "Installer created but expected file not found:"},
    "linux_sh_not_found": {"zh": "警告: 未找到 %s，跳过 Linux 打包", "en": "WARNING: %s not found, skipping Linux packaging"},
    "building_linux": {"zh": "制作 Linux 包...", "en": "Building Linux packages..."},
    "linux_failed": {"zh": "Linux 打包失败 (code=%d)", "en": "Linux packaging failed (code=%d)"},
    "building_macos": {"zh": "制作 macOS 包（.app/.dmg）...", "en": "Building macOS packages (.app/.dmg)..."},
    "macos_failed": {"zh": "macOS 打包失败 (code=%d)", "en": "macOS packaging failed (code=%d)"},
    "installer_only_unsupported": {
        "zh": "错误: --installer-only 不支持当前目标 %s",
        "en": "ERROR: --installer-only not supported for target %s",
    },
    "cross_compile_not_supported": {
        "zh": "错误: PyInstaller 不支持交叉编译，在 Linux 上无法生成 Windows 可执行文件。\n      请使用 GitHub Actions（推送到 main 或手动触发 workflow）或在 Windows 机器上运行此脚本。",
        "en": "ERROR: PyInstaller does not support cross-compilation. Cannot produce a Windows executable from Linux.\n       Use GitHub Actions (push to main or trigger workflow_dispatch) or run this script on a Windows machine.",
    },
}

_lang = "zh"


def _set_lang(lang):
    global _lang
    if lang in ("zh", "en"):
        _lang = lang


def L(key, *args):
    msg = _MSGS.get(key, {}).get(_lang, str(key))
    if args:
        return msg % args
    return msg


def build_version_for_tag(tag):
    # 各平台安装包使用数字版本，渠道由 Git 标签和 Actions 产物名区分。
    if not tag:
        return get_version()
    match = re.fullmatch(r"(?:release|prerelease)-([0-9]+\.[0-9]+\.[0-9]+)", tag)
    if not match:
        raise ValueError("expected release-X.Y.Z or prerelease-X.Y.Z")
    return match.group(1)


def check_tag_packages(target, version, arch, package):
    # 上传多种格式时，缺少任意一种都应使构建失败。
    if target == "Windows":
        names = [f"OhMyMeme-{version}-setup.exe"]
    elif target == "Darwin":
        names = [f"OhMyMeme-v{version}-{get_macos_arch(arch)}.dmg"]
    else:
        machine = arch or platform.machine().lower()
        cpu = "aarch64" if machine in ("aarch64", "arm64") else "x86_64"
        deb = "arm64" if cpu == "aarch64" else "amd64"
        formats = {
            "appimage": f"{cpu}.AppImage", "deb": f"{deb}.deb", "rpm": f"{cpu}.rpm"
        }
        names = [
            f"OhMyMeme-v{version}-{suffix}" for kind, suffix in formats.items()
            if package in ("all", kind)
        ]
    for name in names:
        path = BUILD_DIR / name
        if not path.is_file() or not path.stat().st_size:
            raise FileNotFoundError(f"Missing or empty package: {path}")


def set_version(v: str):
    """临时改写 ohmymeme/__init__.py 的 __version__（nightly 构建用，构建后恢复）"""
    init_py = PACKAGE_DIR / "__init__.py"
    content = init_py.read_text(encoding="utf-8")
    new_content = re.sub(
        r'__version__\s*=\s*"[^"]*"',
        '__version__ = "%s"' % v,
        content,
        count=1,
    )
    init_py.write_text(new_content, encoding="utf-8")


def check_pyinstaller():
    try:
        __import__("PyInstaller")
    except ImportError:
        print(L("pyinstaller_not_found"))
        sys.exit(1)


def ensure_vue_frontend():
    """确保 Vue 前端产物存在（dist/ 被 gitignore），缺失则 npm ci + vite build"""
    dist_js = SRC_DIR / "webui" / "dist" / "ohmymeme-desktop.js"
    if dist_js.exists():
        return
    if not (PROJECT_ROOT / "package.json").exists():
        print("WARNING: package.json not found, cannot build Vue frontend")
        return
    npx = "npx.cmd" if IS_WINDOWS else "npx"
    cmds = []
    if not (PROJECT_ROOT / "node_modules").exists():
        ci = "npm.cmd" if IS_WINDOWS else "npm"
        lock = PROJECT_ROOT / "package-lock.json"
        cmd = [ci, "ci"] if lock.exists() else [ci, "install"]
        cmds.append(cmd)
    cmds.append([npx, "vite", "build"])
    for c in cmds:
        print("Running:", " ".join(c))
        result = _run_bounded(c, cwd=str(PROJECT_ROOT))
        if result.returncode != 0:
            print(L("vue_build_failed"))
            sys.exit(result.returncode)
    if not dist_js.exists():
        print(L("vue_build_failed"))
        sys.exit(1)


def clean():
    out_dir = BUILD_DIR / APP_NAME
    if out_dir.is_dir():
        shutil.rmtree(out_dir, ignore_errors=True)
    build_dir = PROJECT_ROOT / "build" / APP_NAME
    if build_dir.is_dir():
        shutil.rmtree(build_dir, ignore_errors=True)
    spec_file = PROJECT_ROOT / ("%s.spec" % APP_NAME)
    if spec_file.exists():
        spec_file.unlink()


# 为 PyInstaller 默认清单补齐新旧 Windows 的 DPI 声明。
def _windows_dpi_manifest():
    from PyInstaller.utils.win32.winmanifest import create_application_manifest

    with minidom.parseString(create_application_manifest()) as manifest:
        settings = manifest.getElementsByTagNameNS(
            "urn:schemas-microsoft-com:asm.v3", "windowsSettings"
        )[0]
        for year, name, value in (
            (2016, "dpiAwareness", "PerMonitorV2, PerMonitor"),
            (2005, "dpiAware", "true/pm"),
        ):
            namespace = f"http://schemas.microsoft.com/SMI/{year}/WindowsSettings"
            for previous in settings.getElementsByTagNameNS(namespace, name):
                settings.removeChild(previous)
            setting = manifest.createElementNS(namespace, name)
            setting.setAttribute("xmlns", namespace)
            setting.appendChild(manifest.createTextNode(value))
            settings.appendChild(setting)
        return manifest.toxml()


def build_pyinstaller(
    target=None, worker_runtime=None, arch=None, *, require_managed=False
):
    # 显式工件必须在清理输出、前端构建或调用冻结工具之前静态校验。
    runtime = None
    if worker_runtime is not None:
        target = target or platform.system()
        runtime = validate_build_runtime(worker_runtime, target, arch)
        if require_managed:
            document = json.loads((runtime / "runtime.json").read_text("utf-8"))
            if not document.get("managed_environment"):
                raise ValueError("tag builds require a runtime with uv")
        if any(runtime.is_relative_to(path.resolve()) for path in _compiler_cleanup_paths()):
            raise ValueError("worker runtime overlaps build cleanup paths")
    check_pyinstaller()
    ensure_vue_frontend()
    clean()
    with _cleanup_owned_on_failure(_compiler_cleanup_paths()):
        version = get_version()
        sep = ";" if IS_WINDOWS else ":"

        cmd = [
            PYTHON, "-m", "PyInstaller",
            "--onedir",
            "--name", APP_NAME,
            "--distpath", str(BUILD_DIR),
            "--specpath", str(PROJECT_ROOT / "build"),
            "--noconfirm",
            "--clean",
            "--add-data", str(SRC_DIR / "webui") + sep + "ohmymeme/webui",
            "--add-data", str(SRC_DIR / "resources") + sep + "ohmymeme/resources",
            "--add-data", str(PROJECT_ROOT / "LICENSE") + sep + "ohmymeme/LICENSE",
            "--hidden-import", "ohmymeme.composition.cli",
            "--collect-data", "ohmymeme_plugin_sdk",
            "--collect-submodules", "watchdog",
            str(PROJECT_ROOT / "scripts" / "launcher.py"),
        ]

        exclude = [
            "numpy", "PyQt5", "PyQt5.QtCore", "PyQt5.QtGui",
            "PyQt5.QtWidgets", "PyQt5.QtNetwork", "PyQt5.QtSvg",
            "psutil", "setuptools", "pkg_resources", "pyreadline3",
            "yaml", "tornado", "jaraco", "jaraco.text", "jaraco.functools",
        ]
        for m in exclude:
            cmd += ["--exclude-module", m]

        if target == "Windows" or (target is None and IS_WINDOWS):
            icon = str(SRC_DIR / "resources" / "icon.ico")
            cmd += ["--windowed", "--icon=" + icon]
            cmd += ["--manifest", _windows_dpi_manifest()]
        elif target == "Linux":
            icon_png = SRC_DIR / "resources" / "icon.png"
            if icon_png.exists():
                cmd += ["--icon=" + str(icon_png)]
            # pynput 的收集钩子需要导入包，无 X11 显示的构建机无法自动发现后端。
            cmd += [
                "--hidden-import", "pynput.keyboard._xorg",
                "--hidden-import", "pynput.mouse._xorg",
            ]
            _add_linux_gi_flags(cmd, sep)
        elif target == "Darwin":
            icon_icns = _ensure_icns()
            cmd += ["--windowed"]
            if icon_icns:
                cmd += ["--icon=" + str(icon_icns)]

        print(L("running"), " ".join(cmd))
        result = _run_bounded(cmd, cwd=str(PROJECT_ROOT))
        if result.returncode != 0:
            print(L("build_failed", result.returncode))
            sys.exit(result.returncode)
        if runtime is not None:
            _embed_worker_runtime(runtime, target)

        print(L("build_done"), BUILD_DIR / APP_NAME)
        return version


# 冻结完成后原样复制 sidecar，避开 PyInstaller 原生二进制分析、重写与重签。
def _embed_worker_runtime(runtime, target):
    from ohmymeme_plugin_sdk.runtime_bundle import copy_runtime_bundle

    onedir = BUILD_DIR / APP_NAME / "_internal"
    if not onedir.is_dir():
        raise ValueError("PyInstaller does not contain the expected onedir layout")
    copy_runtime_bundle(runtime, onedir / "ohmymeme" / "worker-runtime", target)
    if target == "Darwin":
        app_dir = BUILD_DIR / (APP_NAME + ".app")
        resources = app_dir / "Contents" / "Resources"
        if not resources.is_dir():
            raise ValueError("PyInstaller does not contain the expected macOS app layout")
        copy_runtime_bundle(runtime, resources / "worker-runtime", target)
        _sign_macos_app(app_dir)


def _add_linux_gi_flags(cmd, sep):
    """Linux 目标追加 PyGObject/GTK 收集参数（issue #58：打包 gi + WebKit2/Soup typelib）"""
    hooks_dir = PROJECT_ROOT / "scripts" / "hooks"
    if hooks_dir.is_dir():
        cmd += ["--additional-hooks-dir", str(hooks_dir)]
    cmd += ["--collect-all", "gi"]
    cmd += ["--hidden-import", "gi.repository.Gtk"]
    cmd += ["--hidden-import", "gi.repository.WebKit2"]
    cmd += ["--hidden-import", "gi.repository.Soup"]
    # 系统 typelib 目录（构建环境装有 python3-gi / gir1.2-webkit2 时整体收集，作为 hooks 之外的安全网）
    for typelib_dir in (
        "/usr/lib/x86_64-linux-gnu/girepository-1.0",
        "/usr/lib/girepository-1.0",
        "/usr/lib64/girepository-1.0",
        "/usr/local/lib/girepository-1.0",
        "/usr/lib/aarch64-linux-gnu/girepository-1.0",
    ):
        if os.path.isdir(typelib_dir):
            cmd += ["--add-data", typelib_dir + sep + "gi_typelibs"]


def build_installer(version, target=None, filename_version=None):
    """生成 InnoSetup 安装包；filename_version 仅用于输出文件名（nightly 版本）"""
    if target is None:
        target = platform.system()
    if target != "Windows":
        print(L("skip_installer"))
        return

    iscc = find_iscc()
    if not iscc:
        print(L("iscc_not_found"))
        return

    dist_dir = BUILD_DIR / APP_NAME
    if not dist_dir.is_dir():
        print(L("outdir_not_found"), dist_dir)
        print(L("run_build_first"))
        return

    iss_template = PROJECT_ROOT / "scripts" / "installer" / "windows.iss"
    if not iss_template.exists():
        print(L("iss_not_found"), iss_template)
        return

    filename_version = filename_version or version
    # InnoSetup 要求 AppVersion 为纯数字版本；nightly 时文件名可含 -nightly 后缀
    numeric_version = re.match(r"^\d+(\.\d+)*", filename_version)
    app_version = numeric_version.group(0) if numeric_version else version
    iss_content = iss_template.read_text(encoding="utf-8")
    iss_content = iss_content.replace(
        '#define MyAppVersion "0.1.0"',
        '#define MyAppVersion "%s"' % app_version,
    )
    iss_content = iss_content.replace(
        "OutputBaseFilename=OhMyMeme-{#MyAppVersion}-setup",
        "OutputBaseFilename=OhMyMeme-%s-setup" % filename_version,
    )
    source_dir_abs = str(dist_dir.resolve())
    iss_content = iss_content.replace(
        '#define SourceDir "..\\..\\dist\\OhMyMeme"',
        '#define SourceDir "%s"' % source_dir_abs,
    )
    iss_content = iss_content.replace(
        'OutputDir=..\\..\\dist',
        'OutputDir=%s' % str(BUILD_DIR.resolve()),
    )

    print(L("building_installer"))
    with installer_script(iscc, iss_content, BUILD_DIR) as iss_temp:
        result = _run_bounded(
            [iscc, str(iss_temp)],
            cwd=str(PROJECT_ROOT),
        )
    if result.returncode != 0:
        sys.exit(result.returncode)

    output_name = "%s-%s-setup.exe" % (APP_NAME, filename_version)
    installer = BUILD_DIR / output_name
    if installer.exists():
        print(L("installer_done"), installer)
    else:
        print(L("installer_not_found"), installer)


def build_linux_packages(version, package="all", pkg_version=None, arch=None):
    build_sh = PROJECT_ROOT / "scripts" / "installer" / "linux" / "build.sh"
    if not build_sh.exists():
        print(L("linux_sh_not_found", build_sh))
        return

    env = os.environ.copy()
    env["SKIP_PYINSTALLER"] = "1"
    # deb/rpm 的 Version 字段必须是数字开头；nightly 时回退到基础版本号
    if pkg_version:
        env["OHMYMEME_PKG_VERSION"] = pkg_version
    # 传递架构参数给 build.sh
    if arch:
        # 统一架构名称：aarch64 -> aarch64, arm64 -> aarch64
        env["OHMYMEME_ARCH"] = "aarch64" if arch in ("arm64", "aarch64") else arch
    print(L("building_linux"))
    result = _run_bounded(
        ["bash", str(build_sh), package],
        cwd=str(PROJECT_ROOT),
        env=env,
    )
    if result.returncode != 0:
        print(L("linux_failed", result.returncode))
        sys.exit(result.returncode)


def _ensure_icns():
    """将 icon.png 转为 macOS .icns（PyInstaller 需要）；成功返回路径，失败返回 None"""
    png = SRC_DIR / "resources" / "icon.png"
    icns = BUILD_DIR / "OhMyMeme.icns"
    if not png.exists():
        return None
    # icon.png 存在但 icns 未生成或已过期时重新生成
    if icns.exists() and icns.stat().st_mtime >= png.stat().st_mtime:
        return icns
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    try:
        import tempfile

        from PIL import Image

        tmp = tempfile.mkdtemp()
        iconset = Path(tmp) / "icon.iconset"
        iconset.mkdir(parents=True, exist_ok=True)
        img = Image.open(png).convert("RGBA")
        # iconset 各尺寸（标准 macOS 图标集），按规范名导出
        for px, name in [
            (16, "icon_16x16.png"),
            (32, "icon_16x16@2x.png"),
            (32, "icon_32x32.png"),
            (64, "icon_32x32@2x.png"),
            (128, "icon_128x128.png"),
            (256, "icon_128x128@2x.png"),
            (256, "icon_256x256.png"),
            (512, "icon_256x256@2x.png"),
            (512, "icon_512x512.png"),
            (1024, "icon_512x512@2x.png"),
        ]:
            resized = img.resize((px, px), Image.LANCZOS)
            resized.save(iconset / name)
        # 用 iconutil 生成 .icns（macOS 自带）
        try:
            result = _run_bounded(
                ["iconutil", "-c", "icns", str(iconset), "-o", str(icns)],
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                print("WARNING: iconutil failed:", result.stderr or result.stdout)
                return None
            return icns
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        print("WARNING: failed to generate .icns:", e)
        return None


def get_macos_arch(arch=None):
    """返回 macOS 架构名（arm64 / x86_64）；未指定时按当前机器检测"""
    if arch:
        return arch
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    return "x86_64"


# 重签外层应用，保留已锁定的 sidecar 文件原始签名与摘要。
def _sign_macos_app(app_dir):
    result = _run_bounded(["codesign", "--force", "--sign", "-", str(app_dir)])
    if result.returncode != 0:
        sys.exit(result.returncode)


def _create_dmg(command):
    # macOS 有时仍占用磁盘映像，复用暂存目录和 -ov 参数有限重试。
    for delay in (0, 3, 9):
        if delay:
            print(f"hdiutil: retrying in {delay}s", file=sys.stderr)
            time.sleep(delay)
        result = _run_bounded(
            command,
            cwd=str(PROJECT_ROOT),
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
        )
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)
        if (
            not result.returncode
            or "create failed - Resource busy" not in result.stderr
        ):
            break
    return result


def build_macos_packages(version, filename_version=None, arch=None):
    """制作 macOS .dmg（内含 .app）；version 用于 dmg 文件名版本段，arch 追加架构后缀"""
    filename_version = filename_version or version
    arch = get_macos_arch(arch)
    app_dir = BUILD_DIR / (APP_NAME + ".app")
    if not app_dir.is_dir():
        print(L("outdir_not_found"), app_dir)
        print(L("run_build_first"))
        return

    info_plist = PROJECT_ROOT / "scripts" / "installer" / "macos" / "Info.plist"
    contents_dir = app_dir / "Contents"
    if not info_plist.is_file() or not contents_dir.is_dir():
        output = info_plist if not info_plist.is_file() else contents_dir
        print(L("outdir_not_found"), output)
        return
    bundled_plist = contents_dir / "Info.plist"
    if (
        not bundled_plist.is_file()
        or bundled_plist.read_bytes() != info_plist.read_bytes()
    ):
        shutil.copy2(info_plist, contents_dir / "Info.plist")
        _sign_macos_app(app_dir)

    print(L("building_macos"))
    dmg_name = "%s-v%s-%s.dmg" % (APP_NAME, filename_version, arch)
    dmg_path = BUILD_DIR / dmg_name
    if dmg_path.exists():
        dmg_path.unlink()

    staging = BUILD_DIR / "dmg-staging"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    # 复制 .app 到暂存目录，并添加 /Applications 软链
    shutil.copytree(app_dir, staging / (APP_NAME + ".app"), symlinks=True)
    try:
        os.symlink("/Applications", staging / "Applications")
    except OSError:
        pass

    try:
        result = _create_dmg(
            [
                "hdiutil",
                "create",
                "-volname",
                APP_NAME,
                "-srcfolder",
                str(staging),
                "-ov",
                "-format",
                "UDZO",
                str(dmg_path),
            ]
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if result.returncode != 0:
        print(L("macos_failed", result.returncode))
        sys.exit(result.returncode)
    if dmg_path.exists():
        print(L("installer_done"), dmg_path)
    else:
        print(L("installer_not_found"), dmg_path)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="OhMyMeme build script (PyInstaller)")
    parser.add_argument("--tag", default=os.environ.get("OHMYMEME_BUILD_TAG") or None,
                        help="release-X.Y.Z or prerelease-X.Y.Z")
    parser.add_argument("--lang", choices=["zh", "en"], default=None,
                        help="Output language (auto-detect: zh locally, en on GitHub Actions)")
    parser.add_argument(
        "--version",
        default=None,
        help="Override version string "
        "(default: read from src/ohmymeme/__init__.py)",
    )
    parser.add_argument(
        "--nightly",
        action="store_true",
        help="Build a nightly (non-stable) release: version is 'nightly'",
    )
    parser.add_argument("--installer-only", action="store_true",
                        help="Only build installer (assumes PyInstaller already ran)")
    parser.add_argument("--build-only", action="store_true",
                        help="Only run PyInstaller, skip installer")
    runtime_options = parser.add_mutually_exclusive_group()
    runtime_options.add_argument("--worker-runtime", default=None,
                                 help="Override the default locked worker runtime")
    runtime_options.add_argument("--base-only", action="store_true",
                                 help="Build the library without a worker runtime")
    parser.add_argument("--package", choices=["all", "appimage", "deb", "rpm"], default="all",
                        help="Linux package type to build (default: all)")
    parser.add_argument("--arch", choices=["arm64", "x86_64", "aarch64"], default=None,
                        help="Architecture (macOS: arm64/x86_64, Linux: aarch64/x86_64, default: auto-detect)")
    target_group = parser.add_mutually_exclusive_group()
    target_group.add_argument("--windows", action="store_true", dest="target_windows",
                              help="Build for Windows")
    target_group.add_argument("--linux", action="store_true", dest="target_linux",
                              help="Build for Linux")
    target_group.add_argument("--macos", action="store_true", dest="target_macos",
                              help="Build for macOS (.app + .dmg)")
    parser.set_defaults(target_windows=False, target_linux=False, target_macos=False)
    args = parser.parse_args()
    if args.tag is not None:
        if not args.tag or any(
            (args.version, args.nightly, args.base_only, args.installer_only)
        ):
            parser.error(
                "--tag requires a versioned build without --version, --nightly, "
                "--base-only or --installer-only"
            )
        try:
            args.version = build_version_for_tag(args.tag)
        except ValueError as error:
            parser.error(str(error))
    if args.base_only and (
        args.installer_only or os.environ.get("OHMYMEME_WORKER_RUNTIME_URL")
        or os.environ.get("OHMYMEME_WORKER_RUNTIME_SHA256")
    ):
        parser.error("--base-only conflicts with --installer-only or configured worker runtime")
    if args.installer_only and args.worker_runtime is not None:
        parser.error("--worker-runtime requires a host build, not --installer-only")

    # --- language detection ---
    if args.lang:
        _set_lang(args.lang)
    elif os.environ.get("GITHUB_ACTIONS") == "true":
        _set_lang("en")
    else:
        _set_lang("zh")

    if args.target_windows:
        if not IS_WINDOWS:
            print(L("cross_compile_not_supported"))
            sys.exit(1)
        target = "Windows"
    elif args.target_linux:
        target = "Linux"
    elif args.target_macos:
        target = "Darwin"
    else:
        target = platform.system()

    # --- version override / nightly ---
    if args.tag and target == "Windows" and not args.build_only and not find_iscc():
        parser.error("Windows tag packages require Inno Setup (ISCC.exe)")
    base_version = get_version()
    build_version = base_version
    if args.nightly:
        build_version = "nightly"
    if args.version:
        build_version = args.version

    # InnoSetup 要求 AppVersion 为纯数字；nightly 时回退到基础版本号
    m = re.match(r"^\d+(\.\d+)*", build_version)
    app_version = m.group(0) if m else base_version

    # nightly / 指定版本时临时改写 __init__.py，构建后恢复
    patched = build_version != base_version
    if patched:
        metadata = PACKAGE_DIR / "__init__.py"
        original = metadata.read_bytes()
    try:
        if patched:
            set_version(build_version)
        if args.installer_only:
            if target == "Windows":
                build_installer(app_version, target=target, filename_version=build_version)
            elif target == "Linux":
                build_linux_packages(build_version, args.package, pkg_version=app_version, arch=args.arch)
            elif target == "Darwin":
                build_macos_packages(build_version, filename_version=build_version, arch=args.arch)
            else:
                print(L("installer_only_unsupported", target))
                sys.exit(1)
        else:
            with configured_runtime(args.worker_runtime, automatic=not args.base_only) as runtime:
                version = build_pyinstaller(
                    target=target, worker_runtime=runtime, arch=args.arch,
                    require_managed=bool(args.tag),
                )
            if args.build_only:
                pass
            elif target == "Windows":
                build_installer(app_version, target=target, filename_version=build_version)
            elif target == "Linux":
                build_linux_packages(version, args.package, pkg_version=app_version, arch=args.arch)
            elif target == "Darwin":
                build_macos_packages(version, filename_version=build_version, arch=args.arch)
        if args.tag and not args.build_only:
            check_tag_packages(target, build_version, args.arch, args.package)
    finally:
        if patched:
            metadata.write_bytes(original)
