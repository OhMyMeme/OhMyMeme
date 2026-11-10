import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.presentation.contracts.bridge import (
    MAIN_BRIDGE_CONTRACT,
    PLUGIN_BRIDGE_SPECS,
    SETTINGS_BRIDGE_CONTRACT,
    BridgeContractError,
    SettingsPatch,
)
from ohmymeme.presentation.desktop.api.main_facade import MainBridgeFacade
from ohmymeme.presentation.desktop.api.settings_facade import SettingsBridgeFacade


# 仅装配假宿主，不创建窗口、worker、网络或真实用户目录。
@pytest.fixture(params=[MainBridgeFacade, SettingsBridgeFacade])
def bridge(request, tmp_path):
    from ohmymeme.composition.container import Container

    facade_type = request.param
    host = Mock()
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"custom": {"type": "string", "x-secret": True}},
    }
    host.descriptor.return_value = (
        {},
        Path("unused"),
        {"settings": {"schema": schema}},
    )
    host.migrate_settings.return_value = {"custom": {"configured": True}}
    host.settings.write.return_value = {"custom": {"configured": False}}
    host.list_plugins.return_value = [{"id": "example.alpha", "can_use": True}]
    host.invoke.return_value = {"custom": [None, True]}
    task = {"task_id": "task:example", "state": "running", "result": None}
    host.start_task.return_value = task
    host.get_task.return_value = task
    host.cancel_task.return_value = dict(task, cancel_requested=True)
    container = Container(tmp_path)
    container.extensions = host
    webui = SimpleNamespace(
        _container=container,
        _cfg=container.config,
        _library=Mock(),
        schedule_hide=Mock(),
        _do_import=Mock(),
        _on_hotkey_change=Mock(),
    )
    facade = (
        facade_type(webui, Mock(), Mock())
        if facade_type is MainBridgeFacade
        else facade_type(webui, Mock())
    )
    yield facade, host, schema
    container.close()


# 两个 Facade 的继承方法均能被桌面公开方法 introspection 发现。
def test_inherited_public_surface_exposes_plugin_bridge_methods(bridge):
    facade, _, _ = bridge
    public = dict(inspect.getmembers(facade, predicate=inspect.ismethod))
    assert set(PLUGIN_BRIDGE_SPECS) <= public.keys()
    for name in PLUGIN_BRIDGE_SPECS:
        assert name not in type(facade).__dict__


# 每个通用方法都消费同一真实宿主 API，不能落回旧 API。
def test_generic_methods_delegate_to_extension_host(bridge):
    facade, host, schema = bridge
    assert facade.plugin_list()["data"] == {
        "api_version": 3,
        "plugins": [{"id": "example.alpha", "can_use": True}],
    }
    assert facade.plugin_invoke("example.alpha", "perform", {"custom": "value"})[
        "data"
    ] == {
        "ok": True,
        "result": {"custom": [None, True]},
    }
    host.invoke.assert_called_once_with("example.alpha", "perform", {"custom": "value"})
    assert facade.plugin_task_start("example.alpha", "run", {})["data"] == {
        "ok": True,
        "task": host.start_task.return_value,
    }
    host.start_task.assert_called_once_with("example.alpha", "run", {})
    assert (
        facade.plugin_task_get("task:example")["data"]["task"]
        == host.get_task.return_value
    )
    host.get_task.assert_called_once_with("task:example")
    assert (
        facade.plugin_task_cancel("task:example")["data"]["task"]["cancel_requested"]
        is True
    )
    host.cancel_task.assert_called_once_with("task:example")
    assert facade.plugin_config_get("example.alpha")["data"] == {
        "ok": True,
        "schema": schema,
        "values": {"custom": {"configured": True}},
    }
    host.migrate_settings.assert_called_once_with("example.alpha")
    patch = {"custom": {"operation": "clear"}}
    assert facade.plugin_config_patch("example.alpha", patch)["data"] == {
        "ok": True,
        "values": {"custom": {"configured": False}},
    }
    host.settings.write.assert_called_once_with("example.alpha", schema, patch)


# 合法 JSON null 请求结果不能被 DTO 的 exclude_none 丢掉。
def test_null_result_is_preserved(bridge):
    facade, host, _ = bridge
    host.invoke.return_value = None
    assert facade.plugin_invoke("example.alpha", "perform", {})["data"] == {
        "ok": True,
        "result": None,
    }


# ID 必须是字符串，arguments 和 patch 必须是 JSON 对象。
@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("plugin_invoke", (True, "perform", {})),
        ("plugin_invoke", ("example.alpha", 1, {})),
        ("plugin_invoke", ("example.alpha", "perform", [])),
        ("plugin_invoke", ("example.alpha", "perform", "private")),
        ("plugin_task_start", ("example.alpha", "run", [])),
        ("plugin_task_get", (1,)),
        ("plugin_task_cancel", (None,)),
        ("plugin_config_get", (False,)),
        ("plugin_config_patch", ("example.alpha", [])),
        ("plugin_config_patch", ("example.alpha", "private")),
        ("plugin_config_patch", ("example.alpha", {"private": object()})),
    ],
)
def test_input_rejected_before_host_access(bridge, method, arguments):
    facade, host, _ = bridge
    result = getattr(facade, method)(*arguments)
    assert result["ok"] is False and result["status"] == "error"
    assert result["error"]["code"] == "contract_violation"
    assert host.mock_calls == []
    assert "private" not in repr(facade._last_bridge_error)


# 宿主异常无论携带什么文本，都只投影为稳定错误码。
@pytest.mark.parametrize("error", [ValueError, RuntimeError, KeyError, OSError])
def test_host_errors_do_not_expose_secret_values(bridge, error):
    facade, host, _ = bridge
    host.invoke.side_effect = error("private-secret")
    result = facade.plugin_invoke(
        "example.alpha", "perform", {"custom": "private-secret"}
    )
    assert result["ok"] is False and result["status"] == "error"
    assert result["error"]["code"] == "extension_error"
    assert "private-secret" not in repr(facade._last_bridge_error)


# 非 JSON 或错误形状的宿主结果不能越过输出契约。
@pytest.mark.parametrize(
    ("method", "host_method", "arguments", "invalid"),
    [
        ("plugin_list", "list_plugins", (), {}),
        ("plugin_invoke", "invoke", ("example.alpha", "perform", {}), object()),
        ("plugin_task_start", "start_task", ("example.alpha", "run", {}), []),
        ("plugin_task_get", "get_task", ("task:example",), "private"),
        ("plugin_task_cancel", "cancel_task", ("task:example",), None),
        ("plugin_config_get", "migrate_settings", ("example.alpha",), []),
        ("plugin_config_patch", "settings.write", ("example.alpha", {}), []),
    ],
)
def test_output_contract_is_enforced(bridge, method, host_method, arguments, invalid):
    facade, host, _ = bridge
    inner = host
    for part in host_method.split("."):
        inner = getattr(inner, part)
    inner.return_value = invalid
    result = getattr(facade, method)(*arguments)
    assert result["ok"] is False and result["status"] == "error"
    assert result["error"]["code"] == "contract_violation"


# 根 SettingsPatch 不接纳插件字段，插件专属 schema 留在插件边界。
def test_generic_contract_does_not_expand_root_settings():
    assert "custom" not in SettingsPatch.model_fields
    for contract in (MAIN_BRIDGE_CONTRACT, SETTINGS_BRIDGE_CONTRACT):
        assert set(PLUGIN_BRIDGE_SPECS) <= set(contract.methods)
        with pytest.raises(BridgeContractError):
            contract.validate_input("save_settings", ({"custom": "private"},))
        with pytest.raises(BridgeContractError):
            contract.validate_input("plugin_list", ({},))


# 生成产物中的签名与公开继承 surface 一致，而非手写通用方法 fixture。
def test_generated_sdk2_surface_matches_public_methods():
    root = Path(__file__).resolve().parents[2]
    schema = json.loads((root / "schemas/bridge/bridge.schema.json").read_bytes())
    surface = schema["x-bridge-methods"]
    assert set(surface) == set(PLUGIN_BRIDGE_SPECS)
    dto = root / "src/ohmymeme/presentation/frontend/main/shared/generated/bridge.ts"
    content = dto.read_text(encoding="utf-8")
    assert "export interface PluginBridgeApi" in content
    assert "arguments_: JsonObjectModel" in content
    assert " arguments: JsonObjectModel" not in content
    for name, declaration in surface.items():
        expected = list(inspect.signature(getattr(MainBridgeFacade, name)).parameters)[
            1:
        ]
        assert [argument["name"] for argument in declaration["arguments"]] == expected
        assert f"{name}(" in content
        assert f"Promise<BridgeResult<{declaration['result']}>>" in content
