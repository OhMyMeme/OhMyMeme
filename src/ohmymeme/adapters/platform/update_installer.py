import hashlib
import logging
import os
import platform
import subprocess

from ohmymeme.domain.update import normalize_sha256

logger = logging.getLogger(__name__)


def needs_appimage_fallback(path):
    # 无 FUSE 时使用 AppImage 自解包模式。
    return path.lower().endswith(".appimage") and not os.path.exists("/dev/fuse")


def install_dmg_macos(path):
    # 挂载 dmg，复制应用并卸载镜像。
    try:
        result = subprocess.run(
            ["hdiutil", "attach", path, "-nobrowse"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode != 0:
            logger.error("hdiutil attach failed: %s", result.stderr)
            return False
        mount_point = ""
        for line in result.stdout.splitlines():
            if "/Volumes/" in line:
                mount_point = "/Volumes/" + line.split("/Volumes/", 1)[1].strip()
                break
        if not mount_point or not os.path.isdir(mount_point):
            logger.error("dmg mount point not found: %s", result.stdout)
            return False
        app_names = [name for name in os.listdir(mount_point) if name.endswith(".app")]
        if not app_names:
            logger.error("no .app found in dmg")
            return False
        try:
            subprocess.run(
                [
                    "ditto",
                    os.path.join(mount_point, app_names[0]),
                    os.path.join("/Applications", app_names[0]),
                ],
                check=True,
                timeout=300,
            )
        except subprocess.CalledProcessError as error:
            logger.error("copy .app to /Applications failed: %s", error)
            return False
        finally:
            subprocess.run(
                ["hdiutil", "detach", mount_point], capture_output=True, text=True
            )
        subprocess.Popen(["open", "/Applications"], start_new_session=True)
        return True
    except Exception as error:
        logger.error("macos install failed: %s", error)
        return False


def run_installer(path, expected_sha256=None):
    # 启动前再次核对实际文件，防止下载完成后被替换。
    expected = normalize_sha256(expected_sha256)
    if not path or not expected or not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != expected:
                return False
        system = platform.system()
        if system == "Windows":
            os.startfile(path)
            return True
        if system == "Linux":
            os.chmod(path, 0o755)
            command = [path]
            if needs_appimage_fallback(path):
                command.append("--appimage-extract-and-run")
            subprocess.Popen(command, shell=False, start_new_session=True)
            return True
        if system == "Darwin":
            return install_dmg_macos(path)
    except Exception as error:
        logger.error("run installer failed: %s", error)
    return False
