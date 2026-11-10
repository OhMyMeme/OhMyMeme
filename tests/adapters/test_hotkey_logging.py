import logging
from types import SimpleNamespace

from ohmymeme.adapters.platform.hotkey import GlobalHotkey, logger


def test_instances_write_only_to_their_injected_directories(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    first = GlobalHotkey(tmp_path / "first")
    second = GlobalHotkey(tmp_path / "second")
    try:
        first._log_hotkey_event("info", "first event")
        second._log_hotkey_event("info", "second event")
        first_text = (tmp_path / "first" / "hotkey.log").read_text(encoding="utf-8")
        second_text = (tmp_path / "second" / "hotkey.log").read_text(encoding="utf-8")
        assert "first event" in first_text and "second event" not in first_text
        assert "second event" in second_text and "first event" not in second_text
    finally:
        for instance in (first, second):
            if instance._file_logger:
                for handler in instance._file_logger.handlers:
                    handler.close()


def test_missing_root_or_pytest_guard_uses_normal_logger(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert GlobalHotkey()._get_file_logger() is logger
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "guard")
    instance = GlobalHotkey(tmp_path / "guarded")
    assert instance._get_file_logger() is logger
    assert not instance._log_dir.exists()


def test_file_logger_failure_falls_back_without_breaking_events(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    def fail(*args, **kwargs):
        raise OSError("denied")

    monkeypatch.setattr(logging, "FileHandler", fail)
    instance = GlobalHotkey(tmp_path)
    assert instance._get_file_logger() is logger
    instance._log_hotkey_event("warning", "still available")


def test_container_injects_its_own_log_root(tmp_path, monkeypatch):
    from ohmymeme.composition import container as module

    captured = []
    monkeypatch.setattr(
        module, "GlobalHotkey", lambda **kwargs: captured.append(kwargs)
    )
    instance = module.Container.__new__(module.Container)
    instance.config = SimpleNamespace(data_dir=tmp_path)
    instance.create_hotkey()
    assert captured == [{"log_dir": tmp_path}]
