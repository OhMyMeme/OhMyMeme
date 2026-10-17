import base64
import binascii
import hashlib
import hmac
import json
import tempfile
import uuid
from io import BytesIO
from pathlib import Path

from ohmymeme_plugin_sdk import TaskCancelled
from ohmymeme_plugin_sdk.rpc import ChannelClosed, RpcTimeout

from .protocol import MAX_FRAME

MAX_FILE_SIZE = 64 * 1024 * 1024


def _safe_fname(name):
    # v1 仅允许 basename，额外拒绝 Windows 驱动器和控制字符。
    return (
        isinstance(name, str) and bool(name) and len(name) <= 255
        and not name.startswith((".", "/", "\\", "~"))
        and not any(char in name for char in "/\\:")
        and not any(ord(char) < 32 for char in name)
    )


def _detect_ext(data):
    # 保留 v1 PNG/JPEG/GIF/WebP/BMP 的魔数识别。
    for magic, ext in (
        (b"\x89PNG", ".png"), (b"\xff\xd8", ".jpg"),
        (b"GIF87a", ".gif"), (b"GIF89a", ".gif"), (b"BM", ".bmp"),
    ):
        if data.startswith(magic):
            return ext
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return ""


def _validate_image(data):
    # 图片真实可解码且尺寸大于零才写临时文件；宿主 sink 继续施加 20MiB 限制。
    from PIL import Image

    ext = _detect_ext(data)
    if not ext:
        raise ValueError("图片解析失败或超过导入限制")
    try:
        with Image.open(BytesIO(data)) as image:
            image.verify()
        with Image.open(BytesIO(data)) as image:
            if min(image.size) <= 0:
                raise ValueError("invalid image dimensions")
    except (OSError, ValueError, SyntaxError) as error:
        raise ValueError("图片解析失败或超过导入限制") from error
    return ext


def _workfile(workspace, value):
    # 公共服务只返回 workspace 相对导出文件，绝不接受宿主持久路径。
    if (
        not isinstance(value, str) or not value
        or any(char in value for char in "\\:")
        or any(ord(char) < 32 for char in value)
        or any(part in ("", ".", "..") for part in value.split("/"))
    ):
        raise ValueError("非法导出路径")
    root = Path(workspace).resolve(strict=True)
    path = root
    for part in value.split("/"):
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError("非法导出路径")
    path = path.resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("非法导出路径")
    return path


def _reject_json_constant(value):
    # 文件回调不经 IPC 的 JSON 数值验证，仍拒绝非标准 NaN/Infinity。
    raise ValueError("invalid JSON constant")


def _mapping_paths(document):
    # 旧字段语义完全来自宿主返回的插件 migrations 投影，不枚举后端品牌。
    mappings = document.get("mappings")
    if type(mappings) is not list:
        raise ValueError("invalid settings mappings")
    result = {}
    for mapping in mappings:
        if type(mapping) is not dict:
            raise ValueError("invalid settings mapping")
        source, plugin_id = mapping.get("source"), mapping.get("plugin_id")
        target, secret = mapping.get("target"), mapping.get("secret")
        if (
            not isinstance(source, str) or not source or source in result
            or not isinstance(plugin_id, str) or not plugin_id
            or not isinstance(target, str) or not target
            or any(not part for part in target.split("."))
            or type(secret) is not bool
        ):
            raise ValueError("invalid settings mapping")
        result[source] = (plugin_id, target.split("."), secret)
    return result


def _get_path(values, path):
    # 未授权的密钥字段通常不在 export 值中，不创建假空值。
    for part in path:
        if type(values) is not dict or part not in values:
            return False, None
        values = values[part]
    return True, values


def _set_path(values, path, value):
    # 嵌套属性按显式映射拆分，不接受相互覆盖的映射。
    for part in path[:-1]:
        if part not in values:
            values[part] = {}
        if type(values[part]) is not dict:
            raise ValueError("conflicting settings mapping")
        values = values[part]
    if path[-1] in values:
        raise ValueError("conflicting settings mapping")
    values[path[-1]] = value


def _selection_projection(document, mappings):
    # 选择字段和别名全由分享投影提供，不解释 SDK migration 或具体服务含义。
    selection = document.get("selection", {})
    fields = document.get("selection_fields", [])
    if (
        type(selection) is not dict or type(fields) is not list
        or any(not isinstance(key, str) or not key for key in selection)
        or any(not isinstance(value, str) for value in selection.values())
        or any(not isinstance(key, str) or not key for key in fields)
    ):
        raise ValueError("invalid service selection projection")
    allowed = set(fields)
    if len(allowed) != len(fields):
        raise ValueError("duplicate service selection field")
    allowed.update(selection)
    if allowed.intersection(document["base"]) or allowed.intersection(mappings):
        raise ValueError("conflicting service selection field")
    return selection, allowed


def flatten_settings(document, include_secrets):
    # LAN 对外保留 v1 flat config，仅拼接受控分享投影。
    base, plugins = document.get("base"), document.get("plugins")
    if type(base) is not dict or type(plugins) is not dict:
        raise ValueError("invalid shareable settings")
    mappings = _mapping_paths(document)
    selection, _ = _selection_projection(document, mappings)
    result = dict(base)
    for source, (plugin_id, target, secret) in mappings.items():
        if source in base:
            raise ValueError("conflicting settings mapping")
        if secret and not include_secrets:
            continue
        found, value = _get_path(plugins.get(plugin_id, {}), target)
        if found:
            result[source] = value
    result.update(selection)
    return result


def split_settings(config, document, include_secrets):
    # 仅转发已声明字段；未知 flat 与未授权密钥按 v1 忽略，不放宽 Host 输入边界。
    if type(config) is not dict or type(document.get("base")) is not dict:
        raise ValueError("配置格式错误")
    mappings = _mapping_paths(document)
    _, selection_fields = _selection_projection(document, mappings)
    base, plugins, selection = {}, {}, {}
    for source, value in config.items():
        if source in selection_fields:
            if not isinstance(value, str):
                raise ValueError("invalid service selection value")
            selection[source] = value
        elif source in mappings:
            plugin_id, target, secret = mappings[source]
            if secret and not include_secrets:
                continue
            if secret:
                value = (
                    {"operation": "clear"} if value == "" else
                    {"operation": "set", "value": value}
                )
            _set_path(plugins.setdefault(plugin_id, {}), target, value)
        elif source in document["base"]:
            base[source] = value
    result = {"base": base, "plugins": plugins, "include_secrets": include_secrets}
    if selection:
        result["selection"] = selection
    return result


class CommandHandlers:
    # 已授权会话的全部 LAN v1 命令在插件内执行。
    def __init__(self, server):
        self._server = server
        self._context = server.context

    def dispatch(self, msg):
        # 宿主永远看不到 LAN 命令名，只接收公共 service 参数。
        self._context.check_cancelled()
        handlers = {
            "pull_manifest": lambda: self._cmd_pull_manifest(),
            "push_manifest": lambda: self._cmd_push_manifest(msg.get("manifest")),
            "pull_file": lambda: self._cmd_pull_file(msg.get("filename", "")),
            "push_file": lambda: self._cmd_push_file(msg),
            "get_config": lambda: self._cmd_get_config(),
            "send_config": lambda: self._cmd_send_config(msg.get("config")),
            "ping": lambda: {"ok": True, "ver": self._server.version},
        }
        cmd = msg.get("cmd")
        if not isinstance(cmd, str) or cmd not in handlers:
            return {"ok": False, "error": "未知命令"}
        try:
            return handlers[cmd]()
        except TaskCancelled:
            raise
        except Exception:
            # 配置、密钥、远端载荷与宿主异常原文均不经响应泄露。
            return {"ok": False, "error": "请求处理失败或未获授权"}

    def _snapshot(self):
        # 清单本体不跨 16MiB IPC，仅读取本任务内已校验的 64MiB 文件引用。
        result = self._context.call("library@1", "snapshot_file", {})
        if type(result) is not dict:
            raise ValueError("invalid library snapshot")
        path = _workfile(self._context.workspace, result.get("path"))
        try:
            if (
                type(result.get("size")) is not int
                or not 0 <= result["size"] <= MAX_FRAME
            ):
                raise ValueError("invalid snapshot size")
            with path.open("rb") as handle:
                data = handle.read(MAX_FRAME + 1)
            if len(data) != result["size"] or len(data) > MAX_FRAME:
                raise ValueError("snapshot size mismatch")
            digest = result.get("sha256")
            if (
                not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
                or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), digest)
            ):
                raise ValueError("snapshot hash mismatch")
            document = json.loads(
                data.decode("utf-8"), parse_constant=_reject_json_constant
            )
            if type(document) is not dict or type(document.get("memes")) is not list:
                raise ValueError("invalid library snapshot")
            return document
        finally:
            path.unlink(missing_ok=True)

    def _cmd_pull_manifest(self):
        # 保留手机期待的 ok/manifest 信封。
        return {"ok": True, "manifest": self._snapshot()}

    def _cmd_push_manifest(self, manifest):
        # manifest 校验、order/collection 原子提交由公共图库服务消费。
        if type(manifest) is not dict:
            return {"ok": False, "error": "manifest 格式错误"}
        data = json.dumps(
            manifest, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
        if len(data) > MAX_FRAME:
            return {"ok": False, "error": "manifest 超过大小限制"}
        self._context.check_cancelled()
        root = Path(self._context.workspace).resolve(strict=True)
        temporary = None
        cleanup = True
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix="manifest-", suffix=".json", dir=root, delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(data)
            try:
                result = self._context.call("library@1", "apply_metadata_file", {
                    "path": temporary.relative_to(root).as_posix(),
                })
            except (RpcTimeout, ChannelClosed):
                # 无回调完成确认时不能删仍可能被读取的文件，交宿主排空作用域回收。
                cleanup = False
                raise
            if type(result) is not dict or result.get("ok") is not True:
                return {"ok": False, "error": "manifest 格式错误"}
            return {"ok": True, "local_count": len(self._snapshot()["memes"])}
        finally:
            if temporary is not None and cleanup:
                temporary.unlink(missing_ok=True)

    def _cmd_pull_file(self, filename):
        # 不读取宿主 cache；只有显式 workspace 导出结果可用于响应。
        if not _safe_fname(filename):
            return {"ok": False, "error": "非法文件名"}
        result = self._context.call(
            "library@1", "export_file", {"filename": filename}
        )
        if type(result) is not dict:
            raise ValueError("invalid exported file")
        path = _workfile(self._context.workspace, result.get("path"))
        try:
            if type(result.get("size")) is not int:
                raise ValueError("invalid exported size")
            if not 0 <= result["size"] <= MAX_FILE_SIZE:
                return {"ok": False, "error": "文件超过大小限制"}
            with path.open("rb") as handle:
                data = handle.read(MAX_FILE_SIZE + 1)
            if len(data) != result["size"] or len(data) > MAX_FILE_SIZE:
                raise ValueError("exported size mismatch")
            digest = result.get("sha256")
            if (
                not isinstance(digest, str) or len(digest) != 64
                or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), digest)
            ):
                raise ValueError("exported hash mismatch")
            return {
                "ok": True, "filename": filename,
                "data": base64.b64encode(data).decode("ascii"),
            }
        finally:
            path.unlink(missing_ok=True)

    def _cmd_push_file(self, msg):
        # 先完成安全/64MiB/哈希/真实图片校验，不合法内容绝不落盘。
        filename = msg.get("filename", "")
        if not _safe_fname(filename):
            return {"ok": False, "error": "非法文件名"}
        encoded = msg.get("data", "")
        if not encoded:
            return {"ok": False, "error": "缺少文件数据"}
        if not isinstance(encoded, str):
            return {"ok": False, "error": "文件数据解码失败"}
        if len(encoded) > ((MAX_FILE_SIZE + 2) // 3) * 4:
            return {"ok": False, "error": "文件超过大小限制"}
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            return {"ok": False, "error": "文件数据解码失败"}
        if len(data) > MAX_FILE_SIZE:
            return {"ok": False, "error": "文件超过大小限制"}
        digest = hashlib.sha256(data).hexdigest()
        expected = msg.get("sha256")
        if expected is not None and expected != "" and (
            not isinstance(expected, str) or not expected.isascii()
            or not hmac.compare_digest(digest, expected)
        ):
            return {"ok": False, "error": "文件哈希不一致"}
        try:
            ext = _validate_image(data)
        except ValueError:
            return {"ok": False, "error": "图片解析失败或超过导入限制"}
        self._context.check_cancelled()
        root = Path(self._context.workspace)
        directory = root / "uploads"
        directory.mkdir(exist_ok=True)
        path = directory / (uuid.uuid4().hex + ext)
        try:
            path.write_bytes(data)
            result = self._context.call("library.import@1", "import_batch", {
                "items": [{
                    "path": path.relative_to(root).as_posix(),
                    "original_name": filename,
                }],
            })
            if (
                type(result) is not dict
                or type(result.get("imported_ids")) is not list
                or any(type(item) is not int for item in result["imported_ids"])
                or type(result.get("rejected")) is not int
                or result["rejected"] < 0
            ):
                raise ValueError("invalid import result")
            if result["rejected"]:
                return {"ok": False, "error": "图片解析失败或超过导入限制"}
            if not result["imported_ids"]:
                return {"ok": True, "dedup": True}
            ids = result["imported_ids"]
            if len(ids) != 1 or ids[0] <= 0:
                raise ValueError("invalid single-file import identity")
            try:
                description = self._context.call("library@1", "describe", {"ids": ids})
            except TaskCancelled:
                raise
            except Exception:
                return {"ok": False, "error": "图片已导入，但无法查询实际文件名"}
            assets = description.get("assets") if type(description) is dict else None
            if type(assets) is not list or len(assets) != 1:
                return {"ok": False, "error": "图片已导入，但入库描述无效"}
            asset = assets[0]
            if (
                type(asset) is not dict
                or type(asset.get("id")) is not int or asset["id"] != ids[0]
                or not _safe_fname(asset.get("filename"))
                or type(asset.get("size")) is not int or asset["size"] < 0
                or not isinstance(asset.get("sha256"), str)
                or len(asset["sha256"]) != 64
                or any(char not in "0123456789abcdef" for char in asset["sha256"])
            ):
                return {"ok": False, "error": "图片已导入，但入库描述无效"}
            # 只按真实 DB identity 解析名称；隐写解码后的哈希可以与上传内容不同。
            return {"ok": True, "filename": asset["filename"]}
        finally:
            path.unlink(missing_ok=True)

    def _cmd_get_config(self):
        # secret grant 由宿主对本次 export 原生确认，插件不能传 approved。
        include = self._server.allow_secret_config
        result = self._context.call(
            "settings.transfer@1", "export", {"include_secrets": include}
        )
        return {"ok": True, "config": flatten_settings(result, include)}

    def _cmd_send_config(self, config):
        # 全输入预检后逐命名空间原子写；I/O 失败可能部分完成，不是跨文件事务。
        if type(config) is not dict:
            return {"ok": False, "error": "配置格式错误"}
        projection = self._context.call(
            "settings.transfer@1", "export", {"include_secrets": False}
        )
        patch = split_settings(config, projection, self._server.allow_secret_config)
        result = self._context.call("settings.transfer@1", "apply", patch)
        return {"ok": type(result) is dict and result.get("ok") is True}
