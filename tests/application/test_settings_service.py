import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from ohmymeme.adapters.config_store import Config
from ohmymeme.application.settings import Settings


def test_settings_when_saved_then_known_values_persist_and_unknown_input_is_ignored(tmp_path):
    # Given: a real configuration and platform callbacks
    config = Config(tmp_path / "config.json", tmp_path / "data")
    auto_start = []
    settings = Settings(config, lambda: False, auto_start.append)

    # When: the settings service receives a mixed legacy payload
    hotkey = settings.save_settings(
        {"hotkey": "Ctrl+Shift+S", "unknown_setting": "ignored", "auto_start": True}
    )

    # Then: the public result and stored configuration retain legacy semantics
    assert hotkey == "Ctrl+Shift+S"
    assert auto_start == [True]
    assert Config(tmp_path / "config.json").get("hotkey") == "Ctrl+Shift+S"
    assert "unknown_setting" not in config.to_dict()


def test_settings_when_auto_start_fails_then_config_rolls_back_and_save_reports_failure(
    tmp_path,
):
    # Given: a persisted configuration and a platform autostart setter that fails
    config = Config(tmp_path / "config.json", tmp_path / "data")
    config.set("hotkey", "Ctrl+Alt+N")
    config.save()

    def fail_auto_start(_enabled):
        raise OSError("registry denied")

    settings = Settings(config, lambda: False, fail_auto_start)

    # When: users save a new hotkey together with autostart
    with pytest.raises(ValueError):
        settings.save_settings({"hotkey": "Ctrl+Shift+S", "auto_start": True})

    # Then: the change is rolled back in memory and on disk and the call reports failure
    assert config.get("hotkey") == "Ctrl+Alt+N"
    assert config.get("auto_start") is False
    reloaded = Config(tmp_path / "config.json", tmp_path / "data")
    assert reloaded.get("hotkey") == "Ctrl+Alt+N"
    assert reloaded.get("auto_start") is False


def test_settings_when_reset_then_custom_cache_root_survives_and_platform_autostart_disables(
    tmp_path,
):
    # Given: non-default configuration including a user-owned cache root
    cache_dir = tmp_path / "custom-cache"
    config = Config(tmp_path / "config.json", tmp_path / "data")
    config.set("cache_dir", str(cache_dir))
    config.set("hotkey", "Ctrl+Shift+R")
    config.save()
    auto_start = []
    settings = Settings(config, lambda: True, auto_start.append)

    # When: users reset settings from the application service
    result = settings.reset_settings()

    # Then: cache location remains while all reset values and platform state are compatible
    reloaded = Config(tmp_path / "config.json", tmp_path / "data")
    assert result["hotkey"] == "Ctrl+Alt+N"
    assert reloaded.get("cache_dir") == str(cache_dir)
    assert reloaded.cache_dir == cache_dir.resolve()
    assert auto_start == [False]


def test_disabled_hotkey_survives_reload(tmp_path):
    # 显式禁用与缺少配置不同，重启后不能恢复默认组合键。
    path = tmp_path / "config.json"
    settings = Settings(Config(path, tmp_path / "data"), lambda: False, lambda _: None)
    settings.save_settings({"hotkey": "none"})
    assert Config(path, tmp_path / "data").get("hotkey") == "none"


def test_rejected_hotkey_leaves_other_settings_unchanged_and_unchanged_hotkey_saves(tmp_path):
    config = Config(tmp_path / "config.json", tmp_path / "data")
    config.save()
    settings = Settings(config, lambda: False, lambda _: None)
    calls = []

    def reject(hotkey, _persist):
        calls.append(hotkey)
        return False

    with pytest.raises(ValueError, match="hotkey_change_failed"):
        settings.save_settings({"hotkey": "Bogus", "disable_auto_hide": True}, reject)
    assert not config.get("disable_auto_hide")
    settings.save_settings({"hotkey": "Ctrl+Alt+N", "disable_auto_hide": True}, reject)
    assert calls == ["Bogus"]
    assert Config(tmp_path / "config.json").get("disable_auto_hide")


def test_disk_failure_prevents_hotkey_commit_and_restores_memory(tmp_path, monkeypatch):
    config = Config(tmp_path / "config.json", tmp_path / "data")
    config.save()
    settings = Settings(config, lambda: False, lambda _: None)
    applied = []

    def fail(*_):
        raise OSError("disk full")

    def change(hotkey, persist):
        persist()
        applied.append(hotkey)
        return True

    monkeypatch.setattr("ohmymeme.adapters.config_store.os.replace", fail)
    with pytest.raises(ValueError, match="settings_save_failed"):
        settings.save_settings({"hotkey": "Ctrl+Q", "disable_auto_hide": True}, change)
    assert applied == []
    for snapshot in (config, Config(tmp_path / "config.json")):
        assert snapshot.get("hotkey") == "Ctrl+Alt+N"
        assert not snapshot.get("disable_auto_hide")


def test_concurrent_config_save_cannot_publish_rejected_hotkey(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    config = Config(path, tmp_path / "data")
    config.save()
    settings = Settings(config, lambda: False, lambda _: None)
    candidate_ready = Event()
    release_candidate = Event()
    replace = os.replace

    def fail_candidate_once(source, target):
        if target == path and not candidate_ready.is_set():
            candidate_ready.set()
            assert release_candidate.wait(3)
            raise OSError("settings write failed")
        replace(source, target)

    monkeypatch.setattr("ohmymeme.adapters.config_store.os.replace", fail_candidate_once)
    with ThreadPoolExecutor(max_workers=2) as workers:
        candidate = workers.submit(settings.save_settings, {"hotkey": "Ctrl+Q"})
        try:
            assert candidate_ready.wait(3)
            config.set("window_x", 42)
            other_save = workers.submit(config.save)
            assert config.get("hotkey") == "Ctrl+Alt+N"
        finally:
            release_candidate.set()
        with pytest.raises(ValueError, match="settings_save_failed"):
            candidate.result(timeout=3)
        other_save.result(timeout=3)

    restored = Config(path)
    assert restored.get("hotkey") == "Ctrl+Alt+N"
    assert restored.get("window_x") == 42


def test_settings_save_keeps_changes_after_the_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    config = Config(path, tmp_path / "data")
    config.set("window_x", 10)
    settings = Settings(config, lambda: False, lambda _: None)
    replace = os.replace

    def move_while_publishing(source, target):
        config.set("window_x", 20)
        replace(source, target)

    with monkeypatch.context() as patches:
        patches.setattr(
            "ohmymeme.adapters.config_store.os.replace", move_while_publishing
        )
        settings.save_settings({"hotkey": "Ctrl+Q"})
    assert config.get("window_x") == 20
    assert Config(path).get("window_x") == 10

    config.save()
    restored = Config(path)
    assert restored.get("window_x") == 20
    assert restored.get("hotkey") == "Ctrl+Q"


def test_settings_reset_keeps_concurrent_sync_connection_save(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    config = Config(path, tmp_path / "data")
    connection = {"plugin_id": "new.store", "service_id": "objects", "arguments": {}}
    config.set("sync_connection", connection)
    config.save()
    settings = Settings(config, lambda: False, lambda _: None)
    replace = os.replace

    def select_connection_during_reset(source, target):
        config.set("sync_connection", connection)
        replace(source, target)

    with monkeypatch.context() as patches:
        patches.setattr(
            "ohmymeme.adapters.config_store.os.replace", select_connection_during_reset
        )
        settings.reset_settings()
    assert Config(path).get("sync_connection") is None
    assert config.get("sync_connection") == connection

    config.save()
    assert Config(path).get("sync_connection") == connection
