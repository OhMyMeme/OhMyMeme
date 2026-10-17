import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.core.plugins import registry
from ohmymeme.core.plugins.runtime import seeding
from ohmymeme.core.plugins.runtime.manager import (
    PluginRuntimeError,
    PluginRuntimeManager,
)
from ohmymeme.presentation.desktop.api.settings_facade import SettingsBridgeFacade


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    # 使用纯元数据目录，不启动插件进程。
    config = {"disabled_plugins": []}
    cfg = SimpleNamespace(data_dir=tmp_path, get=config.get)
    runtime = Mock()
    runtime.is_running.return_value = False
    runtime.load_failed.return_value = False
    value = registry.PluginCatalog(cfg, runtime)
    (tmp_path / "plugin.json").write_text(
        json.dumps({"id": "source.qqnt", "api_version": 1, "runtime_modules": []}),
        encoding="utf-8",
    )
    spec = {"version": "1", "active": "one", "package_dir": str(tmp_path)}
    monkeypatch.setattr(seeding, "resolve_plugin", lambda *_: spec)
    return value, config, runtime, tmp_path


def test_catalog_read_does_not_start_worker(catalog):
    # 可用状态和 worker 是否启动分离。
    value, _, runtime, _ = catalog
    row = value.status("source.qqnt")
    assert row["can_use"] and not row["running"]
    runtime.ensure.assert_not_called()
    runtime.is_running.assert_called_once_with("source.qqnt")


def test_catalog_preserves_effective_state_until_restart(catalog):
    # 保存禁用意图不伪造本进程已经禁用。
    value, config, _, _ = catalog
    config["disabled_plugins"] = ["source.qqnt"]
    row = value.status("source.qqnt")
    assert row["configured_enabled"] is False
    assert row["effective_enabled"] is True
    assert row["pending_restart"] and row["can_use"]
    restarted = registry.PluginCatalog(value._config)
    row = restarted.status("source.qqnt")
    assert row["can_use"] is False
    assert row["reason"] == "provider_disabled"


def test_catalog_missing_dependency_is_visible_without_importing(catalog, monkeypatch):
    # 缺依赖时只检查模块规格，不导入插件。
    value, _, runtime, root = catalog
    (root / "plugin.json").write_text(
        json.dumps({"runtime_modules": ["missing_dependency"]}), encoding="utf-8"
    )
    monkeypatch.setattr(registry, "find_spec", lambda _: None)
    row = value.status("source.qqnt")
    assert row["available"] and not row["can_use"]
    assert row["reason"] == "dependency_missing"
    assert row["missing_modules"] == ["missing_dependency"]
    runtime.ensure.assert_not_called()


def test_catalog_rejects_incompatible_or_missing_metadata(catalog):
    # 文件存在不等于可用，错误 API 版本和损坏元数据均拒绝。
    value, _, _, root = catalog
    (root / "plugin.json").write_text('{"api_version": 999}', encoding="utf-8")
    assert value.status("source.qqnt")["reason"] == "provider_incompatible"
    (root / "plugin.json").write_text("broken", encoding="utf-8")
    assert value.status("source.qqnt")["can_use"] is False


def test_failed_load_is_not_reported_as_ready(catalog):
    # 显式重载前稳定报告加载失败，而不是反复启动。
    value, _, runtime, _ = catalog
    runtime.load_failed.return_value = True
    assert value.status("source.qqnt")["reason"] == "plugin_load_failed"


def test_lan_feature_requires_host_protocol_dependency(catalog, monkeypatch):
    # 传输插件本身只用标准库，但宿主 LAN 协议缺依赖仍不可使用。
    value, _, _, _ = catalog
    monkeypatch.setattr(registry, "find_spec", lambda _: None)
    row = value.status("transport.lan")
    assert not row["can_use"]
    assert row["missing_modules"] == ["cryptography"]


def test_bridge_rejects_missing_plugin_before_native_dialog():
    # 原有 Bridge 哨兵保留，但未装插件不再打开文件对话框。
    catalog = Mock()
    catalog.require.side_effect = ValueError("plugin_missing")
    api = SettingsBridgeFacade.__new__(SettingsBridgeFacade)
    api._legacy = Mock()
    api._webui = SimpleNamespace(_container=SimpleNamespace(plugin_catalog=catalog))
    assert api.qqnt_pick_ini() == {"ok": False}
    api._legacy.qqnt_pick_ini.assert_not_called()


def test_version_change_blocks_admission_and_invalidates_catalog():
    # 变更期间不接纳新调用，异常也解除阻塞并刷新目录。
    manager = PluginRuntimeManager.__new__(PluginRuntimeManager)
    manager._lock = threading.RLock()
    manager._worker_locks = {}
    manager._workers = {}
    manager._changing = set()
    manager._load_failures = {"source.qqnt": "old"}
    manager._closed = False
    manager.catalog = Mock()
    manager.stop_plugin = Mock()
    with pytest.raises(ValueError, match="failed"):
        with manager.plugin_change("source.qqnt", "install"):
            with pytest.raises(PluginRuntimeError, match="plugin_changing"):
                manager.ensure("source.qqnt")
            raise ValueError("failed")
    assert not manager._changing and not manager._load_failures
    manager.stop_plugin.assert_called_once_with("source.qqnt", "install")
    manager.catalog.invalidate.assert_called_once()
