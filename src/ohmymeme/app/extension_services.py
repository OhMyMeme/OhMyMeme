import hashlib
import json
import os
import tempfile
from pathlib import Path

from ohmymeme_plugin_sdk.validation import validate_json

from ohmymeme.core.assets import is_safe_filename
from ohmymeme.core.config import _config_lock
from ohmymeme.core.imports import ImportPath
from ohmymeme.core.plugins.settings_store import _atomic_write, _json_bytes

from .operations import ResourceKind

MAX_SHARED_METADATA_BYTES = 64 * 1024 * 1024


# 仅接纳协议定义的参数，身份和作用域不能由插件参数替换。
def _arguments(arguments, required=(), optional=()):
    if (
        type(arguments) is not dict
        or not set(required) <= arguments.keys()
        or not arguments.keys() <= set(required) | set(optional)
    ):
        raise ValueError("invalid_service_arguments")
    validate_json(arguments)


# 作用域由宿主创建，兼容映射和对象式任务记录。
def _scope(scope, name):
    return scope[name] if isinstance(scope, dict) else getattr(scope, name)


# 只解析根目录内存在的普通文件，绝不将宿主图库路径当作参数。
def _local_file(root, value):
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or ":" in value
        or any(part in ("", ".", "..") for part in value.split("/"))
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError("unsafe_service_path")
    try:
        root = Path(root).resolve(strict=True)
        path = (root / value).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("unsafe_service_path")
    except (OSError, RuntimeError):
        raise ValueError("unsafe_service_path") from None
    return path


class HostServices:
    # 仅持有宿主工厂与配置服务，不向插件暴露它们的持久路径。
    def __init__(self, sink_factory, settings_store, dialog=None):
        self._sink_factory = sink_factory
        self._settings = settings_store
        self._dialog = dialog
        self._library = None
        self._transfers = None

    # 原生界面就绪后装配公共对话框，不改变插件服务协议。
    def bind_dialog(self, dialog):
        self._dialog = dialog

    # 安装流程复用同一原生确认通道，未绑定时默认拒绝。
    def confirm(self, title, message):
        if self._dialog is None:
            return False
        answer = self._dialog("confirm", {"title": title, "message": message})
        return isinstance(answer, dict) and answer.get("approved") is True

    # 容器注入公共图库投影、导出和元数据提交，不向插件暴露持久路径。
    def bind_library(self, snapshot, export_file, apply_metadata, describe):
        self._library = (snapshot, export_file, apply_metadata, describe)

    # 共享设置是显式投影能力，不是完整 Config 的序列化出口。
    def bind_transfers(self, transfers):
        self._transfers = transfers

    # 取消与作用域结束都使后续服务调用失效。
    def _cancelled(self, scope):
        return (
            _scope(scope, "active") is not True
            or _scope(scope, "cancel_requested")()
            or _scope(scope, "operation").cancel_requested
        )

    # 每次回调在执行前复核作用域，不能借排队回调越过取消边界。
    def _require_active(self, scope):
        if _scope(scope, "active") is not True:
            raise ValueError("operation_inactive")
        if self._cancelled(scope):
            raise ValueError("operation_cancelled")

    # 固定公共服务集合且按当前动作 uses 复核，不支持专用服务或动态方法。
    def dispatch(self, plugin_id, descriptor, scope, service, method, arguments):
        self._require_active(scope)
        action = _scope(scope, "action")
        if service not in action.get("uses", []):
            raise ValueError("service_not_declared")
        methods = {
            "library.import@1": {"import_batch"},
            "library@1": {
                "snapshot",
                "snapshot_file",
                "export_file",
                "apply_metadata",
                "apply_metadata_file",
                "describe",
            },
            "settings.transfer@1": {"export", "apply"},
            "config@1": {"read", "patch"},
            "storage@1": {"get", "put", "delete"},
            "dialog@1": {"pick_path", "confirm"},
            "resource@1": {"resolve"},
        }
        if service not in methods or method not in methods[service]:
            raise ValueError("unsupported_service_method")
        if service == "library.import@1":
            return self._import(scope, arguments)
        if service == "library@1":
            return self._library_call(scope, method, arguments)
        if service == "settings.transfer@1":
            return self._transfer(plugin_id, scope, method, arguments)
        if service == "config@1":
            return self._config(plugin_id, descriptor, scope, method, arguments)
        if service == "storage@1":
            return self._storage(plugin_id, scope, method, arguments)
        if service == "dialog@1":
            _arguments(
                arguments,
                optional=("title", "message", "kind", "multiple", "filters"),
            )
            if self._dialog is None:
                raise ValueError("service_unavailable:dialog@1")
            return self._dialog(method, arguments)
        return self._resource(descriptor, scope, arguments)

    # 图库读取和短事务仍持数据库租约，操作退出前资源不能被释放。
    def _library_call(self, scope, method, arguments):
        if self._library is None:
            raise ValueError("service_unavailable:library@1")
        required = {
            "snapshot": (),
            "snapshot_file": (),
            "export_file": ("filename",),
            "apply_metadata": ("manifest",),
            "apply_metadata_file": ("path",),
            "describe": ("ids",),
        }[method]
        _arguments(arguments, required=required)
        with _scope(scope, "operation").lease(ResourceKind.DATABASE):
            self._require_active(scope)
            if method == "snapshot":
                return self._library[0]()
            if method == "snapshot_file":
                workspace = Path(_scope(scope, "workspace"))
                fd, output = tempfile.mkstemp(
                    prefix="snapshot-", suffix=".json", dir=workspace
                )
                target = Path(output)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        json.dump(
                            self._library[0](),
                            handle,
                            ensure_ascii=False,
                            allow_nan=False,
                            separators=(",", ":"),
                        )
                    if target.stat().st_size > MAX_SHARED_METADATA_BYTES:
                        raise ValueError("metadata_too_large")
                    with target.open("rb") as handle:
                        digest = hashlib.file_digest(handle, "sha256").hexdigest()
                    return {
                        "path": target.relative_to(workspace).as_posix(),
                        "size": target.stat().st_size,
                        "sha256": digest,
                    }
                except BaseException:
                    target.unlink(missing_ok=True)
                    raise
            if method == "describe":
                ids = arguments["ids"]
                if not isinstance(ids, list) or any(
                    type(item) is not int or item <= 0 for item in ids
                ):
                    raise ValueError("invalid_service_arguments")
                return {"assets": self._library[3](ids)}
            if method == "apply_metadata":
                if not isinstance(arguments["manifest"], dict):
                    raise ValueError("invalid_service_arguments")
                self._library[2](arguments["manifest"])
                return {"ok": True}
            if method == "apply_metadata_file":
                path = _local_file(_scope(scope, "workspace"), arguments["path"])
                if path.stat().st_size > MAX_SHARED_METADATA_BYTES:
                    raise ValueError("metadata_too_large")
                data = path.read_bytes()
                self._require_active(scope)
                self._library[2](data)
                return {"ok": True}
            name = arguments["filename"]
            if not isinstance(name, str) or not is_safe_filename(name):
                raise ValueError("unsafe_filename")
            workspace = Path(_scope(scope, "workspace"))
            fd, output = tempfile.mkstemp(prefix="export-", dir=workspace)
            os.close(fd)
            target = Path(output)
            try:
                self._library[1](name, target)
                with target.open("rb") as handle:
                    digest = hashlib.file_digest(handle, "sha256").hexdigest()
                return {
                    "path": target.relative_to(workspace).as_posix(),
                    "size": target.stat().st_size,
                    "sha256": digest,
                }
            except BaseException:
                target.unlink(missing_ok=True)
                raise

    # 密钥授权只存在当前任务作用域，不能由插件传 approved 绕过用户确认。
    def _transfer(self, plugin_id, scope, method, arguments):
        if self._transfers is None:
            raise ValueError("service_unavailable:settings.transfer@1")
        _arguments(
            arguments,
            optional=(
                ("include_secrets",)
                if method == "export"
                else ("base", "plugins", "include_secrets", "selection")
            ),
        )
        include = arguments.get("include_secrets", False)
        if type(include) is not bool:
            raise ValueError("invalid_service_arguments")
        if include and not getattr(scope, "transfer_secret_granted", False):
            if self._dialog is None:
                raise ValueError("secret_transfer_denied")
            answer = self._dialog(
                "confirm",
                {
                    "title": "共享设置中的密钥",
                    "message": (
                        "扩展请求读取或写入共享设置中的密钥。"
                        "仅向可信设备传输，是否允许？"
                    ),
                },
            )
            if not isinstance(answer, dict) or answer.get("approved") is not True:
                raise ValueError("secret_transfer_denied")
            self._require_active(scope)
            scope.transfer_secret_granted = True
        with _scope(scope, "operation").lease(ResourceKind.CONFIG):
            self._require_active(scope)
            if method == "export":
                return self._transfers.export(plugin_id, include)
            return self._transfers.apply(
                plugin_id,
                arguments.get("base", {}),
                arguments.get("plugins", {}),
                include,
                selection=arguments.get("selection"),
            )

    # 导入的内容校验、隐写解码和异常语义全部交给真实 sink。
    def _import(self, scope, arguments):
        _arguments(arguments, required=("items",))
        if type(arguments["items"]) is not list:
            raise ValueError("invalid_service_arguments")
        requests = []
        for item in arguments["items"]:
            _arguments(item, required=("path", "original_name"))
            if not isinstance(item["original_name"], str):
                raise ValueError("invalid_service_arguments")
            path = _local_file(_scope(scope, "workspace"), item["path"])
            requests.append(ImportPath(path, item["original_name"]))
        with _scope(scope, "operation").lease(ResourceKind.DATABASE):
            self._require_active(scope)
            result = self._sink_factory().import_batch(
                tuple(requests), cancelled=lambda: self._cancelled(scope)
            )
            return {
                "imported_ids": list(result.imported_ids),
                "rejected": result.rejected,
            }

    # 插件只能按自身内联 schema 读取和更新配置，任务可读取自己的密钥。
    def _config(self, plugin_id, descriptor, scope, method, arguments):
        _arguments(arguments, required=("patch",) if method == "patch" else ())
        schema = descriptor.get("settings", {}).get("schema")
        if type(schema) is not dict:
            raise ValueError("plugin_settings_unavailable")
        with _scope(scope, "operation").lease(ResourceKind.CONFIG):
            self._require_active(scope)
            if method == "patch":
                self._settings.write(plugin_id, schema, arguments["patch"])
            return self._settings.read(
                plugin_id, schema, include_secrets=method == "read"
            )

    # KV 使用独立文件和共享原子写入，不混入 schema 配置或跨插件命名空间。
    def _storage(self, plugin_id, scope, method, arguments):
        required = ("key", "value") if method == "put" else ("key",)
        _arguments(arguments, required=required)
        key = arguments["key"]
        if not isinstance(key, str) or not key:
            raise ValueError("invalid_storage_key")
        path = self._settings._path(plugin_id).with_name("kv.json")
        if not path.resolve().is_relative_to(self._settings._root.resolve()):
            raise ValueError("unsafe_storage_path")
        with _scope(scope, "operation").lease(ResourceKind.CONFIG), _config_lock(path):
            self._require_active(scope)
            values = json.loads(path.read_bytes()) if path.exists() else {}
            if type(values) is not dict:
                raise ValueError("corrupt_plugin_storage")
            validate_json(values)
            if method == "get":
                return {"found": key in values, "value": values.get(key)}
            if method == "put":
                values[key] = arguments["value"]
                _atomic_write(path, _json_bytes(values))
                return {"ok": True}
            existed = key in values
            if existed:
                del values[key]
                _atomic_write(path, _json_bytes(values))
            return {"deleted": existed}

    # 仅解析当前描述符声明的包内资源；网络资源留待后续明确实现。
    def _resource(self, descriptor, scope, arguments):
        _arguments(arguments, required=("id",))
        resources = [
            item
            for item in descriptor.get("resources", [])
            if item["id"] == arguments["id"]
        ]
        if len(resources) != 1:
            raise ValueError("resource_not_declared")
        resource = resources[0]
        value = resource.get("path")
        if "url" in resource or (isinstance(value, str) and "://" in value):
            raise ValueError("unsupported_network_resource")
        path = _local_file(_scope(scope, "package_dir"), value)
        if "sha256" in resource:
            with path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if digest != resource["sha256"]:
                raise ValueError("resource_digest_mismatch")
        self._require_active(scope)
        return {"path": str(path)}
