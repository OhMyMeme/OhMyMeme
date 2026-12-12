import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
import zipfile
from contextlib import suppress
from pathlib import Path

from ohmymeme_plugin_sdk import TaskCancelled

_QQ_FAVORITE_SUFFIX = "Android/data/com.tencent.mobileqq/Tencent/QQ_Favorite"
_NON_VOLUME_ENTRIES = {"emulated", "emulated/0", "self"}
_MAX_ARCHIVE = 100 * 1024 * 1024
_MAX_EXTRACTED = 256 * 1024 * 1024


# 仅识别既有导出格式，RIFF 必须含 WEBP 签名。
def _detect_ext(data):
    for magic, extension in (
        (b"\x89PNG", ".png"),
        (b"\xff\xd8", ".jpg"),
        (b"GIF87a", ".gif"),
        (b"GIF89a", ".gif"),
        (b"RIFF", ".webp"),
        (b"BM", ".bmp"),
    ):
        if data.startswith(magic) and (extension != ".webp" or data[8:12] == b"WEBP"):
            return extension
    return ""


# 不接受缺失或占位校验值，禁止借宿主工具安装状态放行。
def _verify_file_hash(path, expected):
    if (
        not isinstance(expected, str)
        or len(expected) != 64
        or any(char not in "0123456789abcdef" for char in expected)
    ):
        return False
    try:
        with Path(path).open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest() == expected
    except OSError:
        return False


# 归档先完整审查再解压，拒绝链接、重复、穿越与过量条目。
def _extract_zip_safely(zip_path, destination, check_cancelled=lambda: None):
    root = Path(destination).resolve()
    with zipfile.ZipFile(zip_path) as archive:
        infos = archive.infolist()
        if len(infos) > 10000 or sum(info.file_size for info in infos) > _MAX_EXTRACTED:
            raise ValueError("ADB 归档超限")
        seen = set()
        for info in infos:
            check_cancelled()
            name = info.orig_filename
            path = (root / name).resolve()
            if (
                "\\" in name
                or ":" in name
                or name.startswith("/")
                or any(part in (".", "..") for part in name.split("/"))
                or path == root
                or root not in path.parents
                or str(path).casefold() in seen
            ):
                raise ValueError("ADB 压缩包包含非法或重复路径")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("ADB 压缩包包含符号链接")
            seen.add(str(path).casefold())
        for info in infos:
            check_cancelled()
            archive.extract(info, root)


class MobileQQProvider:
    # 每个工厂独立持有活动进程和私有 ADB 服务端口。
    def __init__(self):
        self._port = None
        self._context = None
        self._processes = set()

    # 固定 SDK2 动作集合，不开放任意方法执行。
    def register(self, registrar):
        registrar.action("inspect", self.inspect)
        registrar.action("pick-tool", self.pick_tool)
        registrar.action("save-settings", self.save_settings)
        registrar.action("help", self.help)
        registrar.action("export", self.run_export)

    # 静态状态查询不运行 ADB，也不探测宿主 PATH。
    def inspect(self, context, arguments):
        grant = context.settings.get("adb_path", "")
        value = context.resolve_path(grant, "execute") if grant else ""
        expected = context.settings.get("adb_sha256", "")
        valid = bool(
            value
            and Path(value).is_absolute()
            and Path(value).is_file()
            and (not expected or _verify_file_hash(value, expected))
        )
        return {
            "ready": valid,
            "path": value,
            "error_code": "" if valid else "adb_missing_or_changed",
            "message": (
                ("ADB 文件已校验" if expected else "ADB 文件可用（未提供校验摘要）")
                if valid
                else "请显式选择完整 Platform Tools 中的 adb；不读取宿主 PATH 或 .adb"
            ),
        }

    # 选择即记录该文件摘要；之后变更必须重新显式选择。
    def pick_tool(self, context, arguments):
        paths = context.call(
            "dialog@1",
            "pick_path",
            {"kind": "file", "mode": "execute", "setting": "adb_path",
             "title": "选择 Platform Tools 中的 adb/adb.exe"},
        ).get("grants", [])
        if not paths:
            return {"cancelled": True}
        grant = paths[0]["grant_id"]
        path = Path(context.resolve_path(grant, "execute"))
        if (
            not path.is_absolute()
            or not path.is_file()
            or path.name.lower() not in ("adb", "adb.exe")
        ):
            return {"error": "请选择有效的 adb 或 adb.exe 文件"}
        try:
            with path.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
        except OSError:
            return {"error": "无法读取所选 ADB 文件，请检查文件权限"}
        context.call(
            "config@1",
            "patch",
            {"patch": {"adb_path": grant, "adb_sha256": digest}},
        )
        return {"grant_id": grant, "display_path": paths[0]["display_path"]}

    # 仅保存下载开关，工具信任值只能由显式选取动作产生。
    def save_settings(self, context, arguments):
        return context.call("config@1", "patch", {"patch": arguments})

    # 帮助文本和地址均属于插件资源，不调用宿主帮助 Bridge。
    def help(self, context, arguments):
        path = context.call("resource@1", "resolve", {"id": "adb-help"})["path"]
        return {"text": Path(path).read_text(encoding="utf-8")}

    # 用户授权后下载完整工具目录；已有摘要必须核对，缺摘要不冒充发布验证。
    def _download_tool(self, context):
        context.check_cancelled()
        if context.settings.get("allow_download") is not True:
            raise ValueError("adb_download_not_allowed")
        resource = context.call("resource@1", "resolve", {"id": "adb-policy"})
        policy = json.loads(Path(resource["path"]).read_text(encoding="utf-8"))
        entry = policy.get("platforms", {}).get(platform.system())
        if not entry:
            raise ValueError("adb_unsupported_platform")
        for key in ("archive_sha256", "binary_sha256"):
            value = entry.get(key, "")
            if value and (
                len(value) != 64
                or any(char not in "0123456789abcdef" for char in value)
            ):
                raise ValueError("adb_integrity_invalid: 插件配置的摘要格式无效")
        url = entry["url"]
        if not url.startswith("https://googledownloads.cn/android/repository/"):
            raise ValueError("adb_download_url_rejected")
        root = Path(context.workspace) / "tools"
        root.mkdir()
        archive = root / "platform-tools.zip"
        context.report(
            {
                "status": "downloading_adb",
                "message": (
                    "正在从原上游下载来源获取 ADB："
                    + url
                    + (
                        "（将核对插件提供的摘要）"
                        if all(
                            entry.get(key)
                            for key in ("archive_sha256", "binary_sha256")
                        )
                        else "（未提供完整发布摘要证明）"
                    )
                ),
                "progress": 0,
            }
        )
        try:
            with (
                urllib.request.urlopen(url, timeout=15) as response,
                archive.open("wb") as output,
            ):
                if not response.geturl().startswith(
                    "https://googledownloads.cn/android/repository/"
                ):
                    raise ValueError("adb_download_redirect_rejected")
                done = 0
                while True:
                    context.check_cancelled()
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > _MAX_ARCHIVE:
                        raise ValueError("adb_archive_too_large")
                    output.write(chunk)
                    context.report(
                        {
                            "status": "downloading_adb",
                            "message": "下载 ADB: %d 字节" % done,
                            "bytes_done": done,
                        }
                    )
            if entry.get("archive_sha256") and not _verify_file_hash(
                archive, entry["archive_sha256"]
            ):
                raise ValueError("adb_archive_hash_mismatch")
            _extract_zip_safely(archive, root, context.check_cancelled)
            binary = (root / entry["binary"]).resolve()
            if root.resolve() not in binary.parents or not binary.is_file():
                raise ValueError("adb_binary_missing")
            if entry.get("binary_sha256") and not _verify_file_hash(
                binary, entry["binary_sha256"]
            ):
                raise ValueError("adb_binary_hash_mismatch")
            if os.name != "nt":
                binary.chmod(0o755)
            context.check_cancelled()
            return str(binary)
        except Exception:
            shutil.rmtree(root)
            raise
        finally:
            archive.unlink(missing_ok=True)

    # 已启动的命令必须实际退出；取消和超时先 kill/wait，再允许任务退出。
    def _run_adb(self, adb, args, timeout=30, cleanup=False):
        if not cleanup:
            self._context.check_cancelled()
        if not Path(adb).is_absolute():
            raise ValueError("adb_requires_explicit_path")
        command = [adb] + (["-P", str(self._port)] if self._port else []) + args
        options = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "shell": False,
        }
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.Popen(command, **options)
        self._processes.add(proc)
        deadline = time.monotonic() + timeout
        try:
            while True:
                if not cleanup:
                    self._context.check_cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    out, error = proc.communicate(timeout=min(0.2, remaining))
                    return subprocess.CompletedProcess(
                        command, proc.returncode, out, error
                    )
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            if proc.poll() is None:
                raise RuntimeError("adb_process_not_drained")
            self._processes.discard(proc)

    # 主存储、sdcard、TF 卡依次回退，目录探测超时由调用方明确报告。
    def _find_qq_favorite_dir(self, adb):
        self._context.check_cancelled()
        candidates = ["/storage/emulated/0", "/sdcard"]
        try:
            result = self._run_adb(adb, ["shell", "ls", "/storage/"], timeout=10)
            if result.returncode == 0:
                for line in result.stdout.splitlines():
                    entry = line.strip()
                    if (
                        entry
                        and entry not in _NON_VOLUME_ENTRIES
                        and not entry.startswith(".")
                        and "/" not in entry
                        and "\\" not in entry
                    ):
                        candidates.append("/storage/" + entry)
        except (OSError, subprocess.TimeoutExpired):
            pass
        for base in candidates:
            self._context.check_cancelled()
            remote = base + "/" + _QQ_FAVORITE_SUFFIX
            probe = self._run_adb(adb, ["shell", "test", "-d", remote], timeout=10)
            if probe.returncode == 0:
                return remote
        return None

    # 在导出任务内报告设备状态变化，并保留原有等待与取消边界。
    def _wait_device(self, context, adb):
        messages = {
            "adb_no_device": "未连接手机，请连接 USB",
            "adb_unauthorized": "等待授权，请在手机上允许 USB 调试",
            "adb_offline": "设备离线，请重新连接 USB",
            "adb_device_check_failed": "无法检查设备，请检查 USB 连接",
            "adb_device_ready": "设备已就绪",
        }
        deadline = time.monotonic() + 300
        status = "adb_no_device"
        reported = None
        while time.monotonic() < deadline:
            context.check_cancelled()
            try:
                result = self._run_adb(
                    adb, ["devices"], timeout=min(5, deadline - time.monotonic())
                )
            except (OSError, subprocess.TimeoutExpired):
                result = subprocess.CompletedProcess([], 1, "", "")
            _, header, rows = result.stdout.partition("List of devices attached")
            if result.returncode or not header:
                status = "adb_device_check_failed"
            else:
                devices = [line.split() for line in rows.splitlines() if "\t" in line]
                if len(devices) > 1:
                    raise ValueError("adb_multiple_devices: 检测到多台设备，请只连接一台")
                state = devices[0][1] if devices and len(devices[0]) >= 2 else ""
                status = {
                    "device": "adb_device_ready",
                    "unauthorized": "adb_unauthorized",
                    "": "adb_no_device",
                }.get(state, "adb_offline")
            if status != reported:
                context.report(
                    {"status": status, "progress": 20, "message": messages[status]}
                )
                reported = status
            if status == "adb_device_ready":
                return devices[0][0]
            for _ in range(20):
                context.check_cancelled()
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
        raise ValueError(f"{status}: {messages[status]}")

    # ZIP 用途不变，目标路径仅来自本次保存对话框，不新增图库导入。
    def run_export(self, context, arguments):
        self._context = context
        adb = None
        started = False
        downloaded_root = None
        try:
            context.check_cancelled()
            selected = context.call(
                "dialog@1",
                "pick_path",
                {
                    "kind": "save",
                    "mode": "write",
                    "lifetime": "operation",
                    "title": "保存 QQ 收藏表情 ZIP",
                    "filters": ["ZIP (*.zip)"],
                    "save_filename": "QQ收藏.zip",
                },
            ).get("grants", [])
            if not selected:
                return {"status": "cancelled", "message": "未选择保存位置"}
            output = Path(context.resolve_path(selected[0]["grant_id"], "write"))
            if (
                not output.is_absolute()
                or output.suffix.lower() != ".zip"
                or not output.parent.is_dir()
            ):
                raise ValueError("zip_output_invalid")
            status = self.inspect(context, {})
            if status["ready"]:
                adb = status["path"]
            elif context.settings.get("allow_download", False):
                adb = self._download_tool(context)
                downloaded_root = Path(context.workspace) / "tools"
            else:
                raise ValueError("adb_missing_or_changed: 请显式选择 ADB 文件")
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                self._port = reservation.getsockname()[1]
            context.report(
                {
                    "status": "starting_adb",
                    "progress": 10,
                    "message": "正在检查 ADB 版本并启动独立端口服务",
                }
            )
            if self._run_adb(adb, ["version"], timeout=10).returncode:
                raise ValueError("adb_version_failed")
            started = True
            if self._run_adb(adb, ["start-server"], timeout=10).returncode:
                raise ValueError("adb_start_failed")
            context.report(
                {
                    "status": "waiting_device",
                    "progress": 20,
                    "message": "正在检查设备连接",
                }
            )
            self._wait_device(context, adb)
            remote = self._find_qq_favorite_dir(adb)
            if not remote:
                raise ValueError(
                    "qq_favorite_missing: 未找到 QQ_Favorite，请检查 QQ 和 TF 卡"
                )
            pull = Path(context.workspace) / "pull"
            pull.mkdir()
            context.report(
                {
                    "status": "pulling",
                    "progress": 30,
                    "message": "设备已就绪，正在读取 QQ 缓存",
                }
            )
            if self._run_adb(adb, ["pull", remote, str(pull)], timeout=120).returncode:
                raise ValueError("adb_pull_failed: 请检查 USB 连接")
            source = pull / "QQ_Favorite"
            if not source.is_dir():
                source = pull
            archive = Path(context.workspace) / "QQ_Favorite.zip"
            context.report(
                {
                    "status": "processing",
                    "progress": 60,
                    "message": "识别图片魔数并打包 ZIP",
                }
            )
            count = 0
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as target:
                for path in sorted(source.iterdir()):
                    context.check_cancelled()
                    if not path.is_file() or path.is_symlink():
                        continue
                    name = path.name
                    if not path.suffix:
                        with path.open("rb") as stream:
                            extension = _detect_ext(stream.read(16))
                        name += extension
                    if name in target.namelist():
                        name = str(count) + "-" + name
                    target.write(path, name)
                    count += 1
            context.check_cancelled()
            # 先排空私有 ADB server 再提交外部 ZIP，取消不留下半成品。
            if self._run_adb(adb, ["kill-server"], timeout=10, cleanup=True).returncode:
                raise RuntimeError("adb_server_not_drained")
            started = False
            context.check_cancelled()
            handle, temporary_name = tempfile.mkstemp(
                prefix=".qq-mobile-", suffix=".tmp", dir=output.parent
            )
            temporary = Path(temporary_name)
            try:
                os.close(handle)
                with (
                    temporary.open("wb") as destination,
                    archive.open("rb") as original,
                ):
                    while True:
                        context.check_cancelled()
                        chunk = original.read(65536)
                        if not chunk:
                            break
                        destination.write(chunk)
                context.check_cancelled()
                os.replace(temporary, output)
            finally:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)
            result = {
                "status": "done",
                "progress": 100,
                "message": "ZIP 导出完成",
                "zip_path": str(output),
                "files": count,
            }
            if downloaded_root is not None:
                result["tool_notice"] = (
                    "ADB 从插件声明的原上游来源下载，不代表正式发布验证"
                )
            context.report(result)
            return result
        except TaskCancelled:
            context.report({"status": "cancelled", "message": "正在取消并排空 ADB"})
            raise
        except Exception as error:
            message = str(error)
            code = (
                message.split(":", 1)[0]
                if isinstance(error, ValueError)
                else "qq_mobile_export_failed"
            )
            if isinstance(error, subprocess.TimeoutExpired):
                code = "adb_command_timeout"
                message = "ADB 命令超时，请检查 USB 连接和设备授权"
            context.report(
                {
                    "status": "error",
                    "message": "ZIP 导出失败",
                    "error_code": code,
                    "error": message,
                }
            )
            raise
        finally:
            try:
                if started and adb:
                    stopped = self._run_adb(
                        adb, ["kill-server"], timeout=10, cleanup=True
                    )
                    if stopped.returncode:
                        context.report(
                            {
                                "status": "error",
                                "message": "ADB 服务尚未排空",
                                "error_code": "adb_server_not_drained",
                                "error": "ADB 独立服务停止失败，请检查工具与设备连接",
                            }
                        )
                        raise RuntimeError("adb_server_not_drained")
                    started = False
            finally:
                try:
                    if (
                        downloaded_root is not None
                        and not started
                        and not self._processes
                    ):
                        shutil.rmtree(downloaded_root)
                finally:
                    self._port = None
                    self._context = None


def create_plugin():
    # 不共享进程或取消状态。
    return MobileQQProvider()
