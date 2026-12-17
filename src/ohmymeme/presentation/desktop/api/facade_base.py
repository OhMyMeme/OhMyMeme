"""Shared validation for desktop bridge facades."""

from collections.abc import Sequence

from ohmymeme.presentation.contracts.bridge import (
    BRIDGE_CONTRACT,
    JsonValue,
    SettingsPatch,
)

_FALSE_IS_FAILURE = frozenset(
    {
        "save_settings",
        "set_meme_tags",
        "get_meme_info",
        "save_meme_info",
        "rename_meme",
        "delete_meme",
        "delete_collection_memes",
        "add_to_collection",
        "add_to_existing_collection",
        "batch_add_to_collection",
        "batch_move_to_collection",
        "set_collection_members",
        "reorder_memes",
        "reorder_collections",
        "reorder_collection_members",
        "delete_collection",
        "delete_collection_tree",
        "rename_collection",
        "record_meme_use",
        "remove_from_recent",
        "clear_recent",
        "remove_from_collection",
        "rescan_cache",
        "start_download",
        "run_downloaded_installer",
        "start_native_drag",
        "open_settings",
    }
)


class FacadeBase:
    """Validate JSON-safe calls and return public envelopes."""

    # 插件调用只访问通用宿主。
    def _extension_call(self, method, args, invoke):
        contract = getattr(self, "_contract", BRIDGE_CONTRACT)
        try:
            checked = contract.validate_input(method, args)
        except (TypeError, ValueError):
            return self._error("contract_violation")
        try:
            host = self._webui._container.extensions
            result = invoke(host, *checked)
        except Exception:
            return self._error("extension_error")
        try:
            return self._success(contract.validate_output(method, result))
        except (TypeError, ValueError):
            return self._error("contract_violation")

    @staticmethod
    def _success(data):
        return {"ok": True, "status": "success", "data": data, "failures": []}

    @staticmethod
    def _error(code):
        return {
            "ok": False,
            "status": "error",
            "error": {
                "code": code,
                "message": "Bridge call failed",
                "retryable": code in {"busy", "internal_error", "extension_error"},
                "details": {},
            },
        }

    # 两个窗口均可发现当前通用插件目录。
    def plugin_list(self):
        return self._extension_call(
            "plugin_list",
            (),
            lambda host: {"api_version": 3, "plugins": host.list_plugins()},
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
            "values": host.migrate_settings(plugin_id),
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
        self,
        method: str,
        args: Sequence[JsonValue],
        failure: JsonValue,
        *,
        preserve_failure: bool = False,
    ) -> JsonValue:
        try:
            contract = getattr(self, "_contract", BRIDGE_CONTRACT)
            checked = contract.validate_input(method, args)
            binding_args = tuple(
                (
                    value.model_dump(exclude_none=True)
                    if isinstance(value, SettingsPatch)
                    else value
                )
                for value in checked
            )
            result = self._bindings[method](*binding_args)
            if method in _FALSE_IS_FAILURE and result is False:
                return self._error("operation_failed")
            if (
                not preserve_failure
                and isinstance(result, dict)
                and result.get("ok") is False
            ):
                return self._error("operation_failed")
            return self._success(contract.validate_output(method, result))
        except RuntimeError:
            return self._error("internal_error")
        except (TypeError, ValueError):
            return self._error("contract_violation")
        except Exception:
            return self._error("internal_error")
