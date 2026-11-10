from types import SimpleNamespace

from ohmymeme.composition import app as bootstrap


def test_run_starts_automation_before_webui_without_opening_gui(monkeypatch):
    calls = []

    class WebUI:
        def set_on_hotkey_change(self, callback):
            pass

        def start(self):
            calls.append("webui")

    class Container:
        config = SimpleNamespace(get=lambda key, default=None: default, data_dir=object())
        db = object()

        def create_webui(self, *args):
            return WebUI()

        def start_automation(self):
            calls.append("automation")

        def close(self, *args):
            calls.append("close")

    class Lifecycle:
        def mark_running(self):
            pass

        def mark_failed(self):
            pass

    monkeypatch.setattr(bootstrap, "cleanup_stale_temp_files", lambda _: None)
    monkeypatch.setattr(bootstrap.platform, "system", lambda: "Linux")
    app = bootstrap.OhMyMemeApp(Container(), lambda: None)
    monkeypatch.setattr(app, "_register_hotkey", lambda: None)
    monkeypatch.setattr(app, "_lifecycle_service", lambda: Lifecycle())
    app.run()
    assert calls == ["automation", "webui", "close"]
