import hmac
import secrets
import threading
import time
from collections import deque

from ohmymeme_plugin_sdk import (
    LIBRARY_EXPORT_PREVIEW,
    LIBRARY_PATCH_METADATA,
    LIBRARY_QUERY,
)
from ohmymeme_plugin_sdk.validation import validate_json

from ohmymeme.application.operations.contracts import ResourceKind
from ohmymeme.domain.manifest import ManifestValidationError, validate_manifest_text
from ohmymeme.domain.paths import is_safe_filename, is_valid_group_name
from ohmymeme.ports.imports import ImportPath
from ohmymeme.ports.plugin_files import PluginFilesPort
from ohmymeme.ports.plugin_stores import (
    PluginPathGrantsPort,
    PluginSettingsPort,
    PluginStorageFactory,
)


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


# 布尔值不能作为图库身份。
def _positive(value):
    return type(value) is int and 1 <= value < 2**63


# 仅接受有界查询和显式过滤条件。
def _validate_query(args):
    _arguments(
        args,
        optional=(
            "ids",
            "after_id",
            "limit",
            "missing_description",
            "untagged",
            "collection_id",
            "exclude_collection_ids",
        ),
    )
    for key in ("ids", "exclude_collection_ids"):
        values = args.get(key, [])
        if (
            type(values) is not list
            or len(values) > 200
            or not all(map(_positive, values))
        ):
            raise ValueError("invalid_service_arguments")
    after = args.get("after_id", 0)
    limit = args.get("limit", 50)
    if (
        type(after) is not int
        or not 0 <= after < 2**63
        or not _positive(limit)
        or limit > 200
        or type(args.get("missing_description", False)) is not bool
        or type(args.get("untagged", False)) is not bool
        or (
            args.get("collection_id") is not None
            and not _positive(args["collection_id"])
        )
    ):
        raise ValueError("invalid_service_arguments")


# 在写入前逐项核对补丁，避免部分接受非法批次。
def _validate_patch(action, args):
    if action.get("execution") == "task" and not {
        "library.transaction",
        "library.write",
    }.intersection(action.get("task", {}).get("resources", [])):
        raise ValueError("resource_declaration_required")
    _arguments(args, required=("items",))
    items = args["items"]
    if type(items) is not list or not 1 <= len(items) <= 100:
        raise ValueError("invalid_service_arguments")
    for item in items:
        _arguments(
            item,
            required=("meme_id", "expected_file_hash"),
            optional=(
                "description",
                "description_mode",
                "name",
                "name_mode",
                "add_tags",
                "remove_tags",
            ),
        )
        if (
            not _positive(item["meme_id"])
            or not isinstance(item["expected_file_hash"], str)
            or not item["expected_file_hash"].strip()
            or item.get("description_mode", "if_empty")
            not in ("if_empty", "replace", "append")
            or item.get("name_mode", "if_empty") not in ("if_empty", "replace")
        ):
            raise ValueError("invalid_service_arguments")
        for key, limit in (("description", 4000), ("name", 255)):
            text = item.get(key)
            if text is not None and (
                not isinstance(text, str) or "\0" in text or len(text) > limit
            ):
                raise ValueError("invalid_service_arguments")
        name = item.get("name")
        if name is not None:
            try:
                validate_manifest_text(name)
            except ManifestValidationError:
                raise ValueError("invalid_service_arguments") from None
            if "\x7f" in name:
                raise ValueError("invalid_service_arguments")
        for key in ("add_tags", "remove_tags"):
            tags = item.get(key, [])
            if (
                type(tags) is not list
                or len(tags) > 64
                or any(
                    not isinstance(tag, str)
                    or "\0" in tag
                    or not 1 <= len(tag.strip()) <= 64
                    for tag in tags
                )
            ):
                raise ValueError("invalid_service_arguments")


class HostServices:
    # 仅持有宿主工厂与配置服务，不向插件暴露它们的持久路径。
    def __init__(
        self,
        sink_factory,
        settings_store: PluginSettingsPort,
        dialog=None,
        *,
        storage_factory: PluginStorageFactory,
        service_files: PluginFilesPort,
        clock=time.monotonic,
    ):
        self._sink_factory = sink_factory
        self._import_key = secrets.token_bytes(32)
        self._files = service_files
        self._settings = settings_store
        self._dialog = dialog
        self._python_environments = None
        self._library = None
        self._metadata = {}
        self._transfers = None
        self._path_grants: PluginPathGrantsPort | None = None
        self._path_authorized = None
        self._notify = None
        self._clipboard = None
        self._clock = clock
        self._notify_lock = threading.Lock()
        self._notify_windows = {}
        self._storage_service = storage_factory(
            settings_store,
            _arguments,
            _scope,
            self._require_active,
            ResourceKind.CONFIG,
        )

    # 原生界面就绪后装配公共对话框，不改变插件服务协议。
    def bind_dialog(self, dialog):
        self._dialog = dialog

    def bind_notify(self, notify):
        if notify is not None and not callable(notify):
            raise ValueError("invalid_notify_provider")
        self._notify = notify

    def bind_clipboard(self, clipboard):
        if clipboard is not None and not callable(clipboard):
            raise ValueError("invalid_clipboard_provider")
        self._clipboard = clipboard

    def available_features(self):
        return (["notify@1"] if self._notify is not None else []) + (
            ["clipboard@1"] if self._clipboard is not None else []
        )

    def bind_path_grants(self, store: PluginPathGrantsPort, authorized):
        # 仅宿主装配授权存储及当前版本授权检查。
        if store is None or not callable(authorized):
            raise ValueError("path_grant_provider_invalid")
        self._path_grants = store
        self._path_authorized = authorized

    def close_path_scope(self, scope):
        if self._path_grants is not None:
            self._path_grants.close_scope(scope.task_id, scope.generation)

    # 安装授权只由宿主发起，独立于插件可调用的普通确认。
    def confirm_install(self, plugin_id, permissions, name, version, upgrading):
        if self._dialog is None:
            return False
        answer = self._dialog(
            "confirm_install",
            {
                "plugin_id": plugin_id,
                "permissions": permissions,
                "name": name,
                "version": version,
                "upgrading": upgrading,
            },
        )
        return isinstance(answer, dict) and answer.get("approved") is True

    # 未绑定原生通道时默认拒绝。
    def confirm(self, title, message):
        if self._dialog is None:
            return False
        answer = self._dialog("confirm", {"title": title, "message": message})
        return isinstance(answer, dict) and answer.get("approved") is True

    # 托管环境的任务管理由扩展宿主注入。
    def bind_python_environments(self, tasks):
        self._python_environments = tasks

    # 容器注入公共图库投影、导出和元数据提交，不向插件暴露持久路径。
    def bind_library(
        self,
        snapshot,
        export_file,
        apply_metadata,
        describe,
        *,
        query=None,
        export_preview=None,
        patch_metadata=None,
    ):
        self._library = (snapshot, export_file, apply_metadata, describe)
        self._metadata = {
            "query": query,
            "export_preview": export_preview,
            "patch_metadata": patch_metadata,
        }

    # 仅公布当前描述符有权使用且已绑定的方法。
    def library_features(self, permissions):
        return [
            feature
            for permission, feature in (
                ("read", LIBRARY_QUERY),
                ("read", LIBRARY_EXPORT_PREVIEW),
                ("write", LIBRARY_PATCH_METADATA),
            )
            if permission in permissions
            and callable(self._metadata.get(feature.split("/")[1]))
        ]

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
        if service == "python.environment@1":
            if type(arguments) is not dict:
                raise ValueError("environment_arguments_invalid")
            if self._python_environments is None:
                raise ValueError("environment_runtime_missing")
            return self._python_environments.call(scope, method, arguments)
        methods = {
            "library.import@1": {"import_batch", "import_grouped_batch"},
            "library@1": {
                "snapshot",
                "snapshot_file",
                "export_file",
                "apply_metadata",
                "apply_metadata_file",
                "describe",
                "query",
                "export_preview",
                "patch_metadata",
            },
            "settings.transfer@1": {"export", "apply"},
            "config@1": {"read", "patch"},
            "storage@1": {"get", "put", "delete", "usage"},
            "dialog@1": {"pick_path", "confirm"},
            "resource@1": {"resolve", "path.resolve"},
            "notify@1": {"show"},
            "clipboard@1": {"write_text"},
        }
        if service not in methods or method not in methods[service]:
            raise ValueError("unsupported_service_method")
        if service == "library.import@1":
            if method == "import_grouped_batch":
                return self._import_grouped(plugin_id, scope, arguments)
            return self._import(scope, arguments)
        if service == "library@1":
            return self._library_call(scope, method, arguments)
        if service == "settings.transfer@1":
            return self._transfer(plugin_id, scope, method, arguments)
        if service == "config@1":
            return self._config(plugin_id, descriptor, scope, method, arguments)
        if service == "storage@1":
            return self._storage_service.call(plugin_id, scope, method, arguments)
        if service == "notify@1":
            _arguments(arguments, required=("title", "message"))
            if any(
                type(arguments[key]) is not str
                or len(arguments[key].encode("utf-8")) > 4096
                for key in ("title", "message")
            ):
                raise ValueError("invalid_service_arguments")
            if self._notify is None:
                raise ValueError("service_unavailable:notify@1")
            with self._notify_lock:
                now = self._clock()
                window = self._notify_windows.setdefault(plugin_id, deque())
                while window and now - window[0] >= 60:
                    window.popleft()
                if len(window) >= 5:
                    raise ValueError("notify_rate_limited")
                window.append(now)
            return self._notify(arguments["title"], arguments["message"])
        if service == "clipboard@1":
            _arguments(arguments, required=("text",))
            if (
                type(arguments["text"]) is not str
                or len(arguments["text"].encode("utf-8")) > 1048576
            ):
                raise ValueError("invalid_service_arguments")
            if self._clipboard is None:
                raise ValueError("service_unavailable:clipboard@1")
            return self._clipboard(arguments["text"])
        if service == "dialog@1":
            if action.get("interaction", "none") not in ("dialog", "native_confirm"):
                raise ValueError("permission_not_declared:dialog")
            if method == "pick_path":
                return self._pick_path(plugin_id, descriptor, scope, arguments)
            _arguments(
                arguments,
                optional=("title", "message", "kind", "multiple", "filters"),
            )
            if self._dialog is None:
                raise ValueError("service_unavailable:dialog@1")
            return self._dialog(method, arguments)
        if method == "path.resolve":
            _arguments(arguments, required=("grant_id", "mode"))
            if self._path_grants is None or self._path_authorized is None:
                raise ValueError("service_unavailable:path_grant")
            return self._path_grants.resolve(
                plugin_id,
                scope.revision,
                scope.task_id,
                scope.generation,
                arguments["grant_id"],
                arguments["mode"],
                active=scope.active,
                authorized=self._path_authorized(plugin_id, scope.revision, descriptor),
            )
        return self._resource(descriptor, scope, arguments)

    def _pick_path(self, plugin_id, descriptor, scope, arguments):
        # 选择器路径只来自原生宿主结果，插件无法提交选择结果或 schema。
        _arguments(
            arguments,
            required=("kind", "mode"),
            optional=(
                "setting",
                "lifetime",
                "title",
                "multiple",
                "filters",
                "save_filename",
            ),
        )
        if (
            self._dialog is None
            or self._path_grants is None
            or self._path_authorized is None
        ):
            raise ValueError("service_unavailable:path_grant")
        if not self._path_authorized(plugin_id, scope.revision, descriptor):
            raise ValueError("permission_denied:grant")
        setting = arguments.get("setting")
        lifetime = arguments.get("lifetime")
        schema = descriptor.get("settings", {}).get("schema")
        if (
            arguments["kind"] not in ("file", "directory", "save")
            or arguments["mode"] not in ("read", "write", "execute")
            or (arguments["kind"] == "save" and arguments["mode"] != "write")
            or ("multiple" in arguments and type(arguments["multiple"]) is not bool)
            or (
                "save_filename" in arguments
                and (
                    arguments["kind"] != "save"
                    or not is_safe_filename(arguments["save_filename"])
                    or len(arguments["save_filename"]) > 255
                )
            )
        ):
            raise ValueError("path_grant_request_invalid")
        if setting is not None:
            if lifetime is not None:
                raise ValueError("path_grant_request_invalid")
            self._path_grants.setting_declaration(
                schema, setting, arguments["kind"], arguments["mode"]
            )
        elif lifetime != "operation":
            raise ValueError("path_grant_request_invalid")
        picked = self._dialog("pick_path", arguments)
        if type(picked) is not dict or set(picked) != {"selected_paths"}:
            raise ValueError("path_grant_selection_invalid")
        self._require_active(scope)
        if not self._path_authorized(plugin_id, scope.revision, descriptor):
            raise ValueError("permission_denied:grant")
        return self._path_grants.issue(
            plugin_id,
            scope.revision,
            scope.task_id,
            scope.generation,
            arguments["kind"],
            arguments["mode"],
            picked["selected_paths"],
            setting=setting,
            lifetime=lifetime,
            schema=schema,
        )

    # 图库读取和短事务仍持数据库租约，操作退出前资源不能被释放。
    def _library_call(self, scope, method, arguments):
        if self._library is None:
            raise ValueError("service_unavailable:library@1")
        if method in self._metadata:
            callback = self._metadata[method]
            if callback is None:
                raise ValueError("service_unavailable:library@1")
            with _scope(scope, "operation").lease(ResourceKind.DATABASE):
                self._require_active(scope)
                if method == "query":
                    _validate_query(arguments)
                    return callback(**arguments)
                if method == "patch_metadata":
                    _validate_patch(_scope(scope, "action"), arguments)
                    return callback(arguments["items"])
                _arguments(
                    arguments,
                    required=("meme_id",),
                    optional=("max_edge", "format", "animated_grid"),
                )
                meme_id = arguments["meme_id"]
                edge = arguments.get("max_edge", 768)
                fmt = arguments.get("format", "jpeg")
                grid = arguments.get("animated_grid", True)
                if (
                    not _positive(meme_id)
                    or type(edge) is not int
                    or not 64 <= edge <= 1024
                    or fmt not in ("jpeg", "png", "webp")
                    or type(grid) is not bool
                ):
                    raise ValueError("invalid_service_arguments")
                return self._files.export_preview(
                    _scope(scope, "workspace"),
                    "." + fmt,
                    lambda path: callback(meme_id, path, edge, fmt, grid),
                )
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
                return self._files.snapshot(
                    _scope(scope, "workspace"), self._library[0]()
                )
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
                data = self._files.read_metadata(
                    _scope(scope, "workspace"), arguments["path"]
                )
                self._require_active(scope)
                self._library[2](data)
                return {"ok": True}
            name = arguments["filename"]
            if not isinstance(name, str) or not is_safe_filename(name):
                raise ValueError("unsafe_filename")
            return self._files.export_file(
                _scope(scope, "workspace"), name, self._library[1]
            )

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
            path = self._files.local_file(_scope(scope, "workspace"), item["path"])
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

    # 父组令牌的上级固定为空，子组令牌还绑定已验证的父组。
    def _import_token(self, identity, parent, group):
        payload = repr((identity, parent, group)).encode()
        signature = hmac.digest(self._import_key, payload, "sha256").hex()
        return f"{group}.{signature}"

    # 失效或串用的令牌不能退回按名称创建。
    def _import_group_id(self, identity, parent, token):
        if isinstance(token, str) and token.isascii() and len(token) <= 84:
            prefix = token.partition(".")[0]
            if prefix.isdecimal():
                group = int(prefix)
                expected = self._import_token(identity, parent, group)
                if hmac.compare_digest(token, expected):
                    return group
        raise ValueError("invalid_import_token")

    # 完整验证所有工作区文件和成员参数后才进入短事务。
    def _import_grouped(self, plugin_id, scope, arguments):
        action = _scope(scope, "action")
        resources = action.get("task", {}).get("resources", [])
        if action.get("execution") != "task" or not {
            "library.transaction",
            "library.write",
        }.intersection(resources):
            raise ValueError("resource_declaration_required")
        _arguments(
            arguments,
            required=("collection_path", "items"),
            optional=("batch_token", "collection_token"),
        )
        names = arguments["collection_path"]
        items = arguments["items"]
        if (
            type(names) is not list
            or len(names) != 2
            or not all(is_valid_group_name(name) for name in names)
            or type(items) is not list
            or not items
        ):
            raise ValueError("invalid_service_arguments")
        identity = (plugin_id, _scope(scope, "revision"))
        parent = child = None
        if "batch_token" in arguments:
            parent = self._import_group_id(identity, None, arguments["batch_token"])
        if "collection_token" in arguments:
            if parent is None:
                raise ValueError("invalid_import_token")
            child = self._import_group_id(
                identity, parent, arguments["collection_token"]
            )

        requests = []
        seen = set()
        for item in items:
            _arguments(
                item,
                required=("client_id", "path", "original_name"),
                optional=("tags", "position"),
            )
            client_id = item["client_id"]
            tags = item.get("tags", [])
            position = item.get("position", 0)
            if (
                type(client_id) is not str
                or not client_id.strip()
                or client_id in seen
                or not is_safe_filename(item["original_name"])
                or type(tags) is not list
                or any(type(tag) is not str or not tag.strip() for tag in tags)
                or type(position) is not int
                or not 0 <= position < 2**63
            ):
                raise ValueError("invalid_service_arguments")
            seen.add(client_id)
            path = self._files.local_file(_scope(scope, "workspace"), item["path"])
            metadata = {
                key: item[key]
                for key in ("client_id", "tags", "position")
                if key in item
            }
            requests.append((ImportPath(path, item["original_name"]), metadata))

        with _scope(scope, "operation").lease(ResourceKind.DATABASE):
            self._require_active(scope)
            result = self._sink_factory().import_grouped_batch(
                requests,
                names,
                parent_id=parent,
                collection_id=child,
                cancelled=lambda: self._cancelled(scope),
            )
        actual_parent = result["parent_id"] or parent
        actual_child = result["collection_id"] or child
        if (
            (parent is not None and parent != actual_parent)
            or (child is not None and child != actual_child)
            or (actual_child is not None and actual_parent is None)
        ):
            raise ValueError("import_group_mismatch")
        return {
            "collection_path": result["collection_path"],
            "batch_token": (
                self._import_token(identity, None, actual_parent)
                if actual_parent
                else ""
            ),
            "collection_token": (
                self._import_token(identity, actual_parent, actual_child)
                if actual_child
                else ""
            ),
            "results": result["results"],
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
        path = self._files.resource(
            _scope(scope, "package_dir"), value, resource.get("sha256")
        )
        self._require_active(scope)
        return {"path": path}
