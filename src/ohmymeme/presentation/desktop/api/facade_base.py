"""Shared validation for desktop bridge facades."""

from collections.abc import Sequence

from ohmymeme.core.schemas.bridge import (
    BRIDGE_CONTRACT,
    BridgeError,
    JsonValue,
    SettingsPatch,
)

from .plugin_dispatch import (
    ACTIONS,
    IMPORT_ACTIONS,
    SYNC_PROVIDERS,
    compatibility_dispatcher,
)


class FacadeBase:
    """Validate a JSON-safe call and project failures to legacy sentinels."""

    # SDK2 调用只访问通用宿主，不实例化旧 API 或进入固定动作矩阵。
    def _extension_call(self, method, args, invoke):
        contract = getattr(self, "_contract", BRIDGE_CONTRACT)
        try:
            checked = contract.validate_input(method, args)
        except (TypeError, ValueError):
            return self._extension_failure(contract, method, "contract_violation")
        try:
            host = self._webui._container.extensions
            result = invoke(host, *checked)
        except Exception:
            return self._extension_failure(contract, method, "extension_error")
        try:
            return contract.validate_output(method, result)
        except (TypeError, ValueError):
            return self._extension_failure(contract, method, "contract_violation")

    # 错误码固定且不采用异常文本，防止密钥进入返回值或内部错误记录。
    def _extension_failure(self, contract, method, code):
        self._last_bridge_error = BridgeError(
            code=code,
            message="extension bridge call rejected",
            details={"method": method},
        )
        return contract.validate_output(method, {"ok": False, "error": code})

    # 两个窗口均可发现当前通用插件目录。
    def plugin_list(self):
        return self._extension_call(
            "plugin_list",
            (),
            lambda host: {"api_version": 2, "plugins": host.list_plugins()},
        )

    # 请求型动作由宿主依声明准入，不按 provider 分支。
    def plugin_invoke(self, plugin_id, action, arguments):
        return self._extension_call(
            "plugin_invoke",
            (plugin_id, action, arguments),
            lambda host, identity, name, values: {
                "ok": True,
                "result": host.invoke(identity, name, values),
            },
        )

    # 长任务返回同一宿主持有的任务快照。
    def plugin_task_start(self, plugin_id, action, arguments):
        return self._extension_call(
            "plugin_task_start",
            (plugin_id, action, arguments),
            lambda host, identity, name, values: {
                "ok": True,
                "task": host.start_task(identity, name, values),
            },
        )

    # 查询只接受宿主任务标识。
    def plugin_task_get(self, task_id):
        return self._extension_call(
            "plugin_task_get",
            (task_id,),
            lambda host, identity: {"ok": True, "task": host.get_task(identity)},
        )

    # 取消结果仍为任务快照，不把取消请求误报为排空完成。
    def plugin_task_cancel(self, task_id):
        return self._extension_call(
            "plugin_task_cancel",
            (task_id,),
            lambda host, identity: {"ok": True, "task": host.cancel_task(identity)},
        )

    # 配置读取使用插件自己的 schema，默认只返回脱敏草稿。
    def plugin_config_get(self, plugin_id):
        return self._extension_call(
            "plugin_config_get", (plugin_id,), self._extension_config_get
        )

    # 描述符仅提供通用配置声明，不向根 SettingsPatch 展开属性。
    def _extension_config_get(self, host, plugin_id):
        schema = host.descriptor(plugin_id)[2]["settings"]["schema"]
        return {
            "ok": True,
            "schema": schema,
            "values": host.settings.read(plugin_id, schema),
        }

    # 显式密钥操作和插件字段校验统一交给通用配置存储。
    def plugin_config_patch(self, plugin_id, patch):
        return self._extension_call(
            "plugin_config_patch", (plugin_id, patch), self._extension_config_patch
        )

    # 写入结果只包含配置存储返回的脱敏值。
    def _extension_config_patch(self, host, plugin_id, patch):
        schema = host.descriptor(plugin_id)[2]["settings"]["schema"]
        return {"ok": True, "values": host.settings.write(plugin_id, schema, patch)}

    def _call(
        self, method: str, args: Sequence[JsonValue], failure: JsonValue
    ) -> JsonValue:
        try:
            self._ensure_legacy()
            contract = getattr(self, "_contract", BRIDGE_CONTRACT)
            checked = contract.validate_input(method, args)
            legacy_args = tuple(
                (
                    value.model_dump(exclude_none=True)
                    if isinstance(value, SettingsPatch)
                    else value
                )
                for value in checked
            )
            if method in ACTIONS[self._surface]:
                webui = getattr(self, "_webui", None)
                catalog = getattr(
                    getattr(webui, "_container", None), "plugin_catalog", None
                )
                provider = None
                if method in IMPORT_ACTIONS:
                    provider = IMPORT_ACTIONS[method][0]
                elif method.startswith("lan_") and method not in (
                    "lan_stop",
                    "lan_get_status",
                ):
                    provider = "transport.lan"
                elif method != "lan_confirm_device":
                    cfg = getattr(self, "_cfg", None)
                    provider = (
                        SYNC_PROVIDERS.get(cfg.get("sync_type", ""))
                        if cfg is not None
                        else None
                    )
                if catalog is not None and provider is not None:
                    catalog.require(provider)
                if not hasattr(self, "_plugin_dispatcher"):
                    webui = getattr(self, "_webui", None)
                    self._plugin_dispatcher = compatibility_dispatcher(
                        self._legacy,
                        self._surface,
                        getattr(webui, "_plugin_action_registry", None),
                        getattr(webui, "_enabled_import_plugins", None),
                    )
                result = self._plugin_dispatcher.dispatch(method, legacy_args)
            else:
                result = getattr(self._legacy, method)(*legacy_args)
            return contract.validate_output(method, result)
        except RuntimeError as error:
            self._last_bridge_error = BridgeError(
                code="internal_runtime_error",
                message=str(error),
                details={"method": method},
            )
            return failure
        except (TypeError, ValueError):
            self._last_bridge_error = BridgeError(
                code="contract_violation",
                message="bridge payload rejected",
                details={"method": method},
            )
            return failure
