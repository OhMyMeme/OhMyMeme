"""启动流程测试 - pytest风格"""

import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["OHMYMEME_TEST"] = "1"

from src.clipboard_util import copy_image_to_clipboard, copy_text
from src.config import Config
from src.crypto_util import decrypt_data, encrypt_data
from src.database import MemeDB
from src.hotkey import GlobalHotkey
from src.tray import _create_default_icon

_SETTINGS_BODY = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "vue-src"
    / "settings"
    / "settings-body.html"
)
_SETTINGS_LEGACY = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "vue-src"
    / "settings"
    / "legacy.js"
)


def _wait_calls(target, count, timeout=2.0):
    """等待后台窗口切换线程写入期望调用次数（托盘/热键回调改为异步执行）"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and len(target.calls) < count:
        time.sleep(0.01)


class _FakeConfig:
    def __init__(self, hotkey_show_at_mouse):
        self.hotkey_show_at_mouse = hotkey_show_at_mouse
        self.disable_auto_hide = False
        self.saved = {}
        self.thumbnail_dir = Path(tempfile.mkdtemp(prefix="ohmm_fake_thumbs_"))

    def get(self, key, default=None):
        if key == "hotkey_show_at_mouse":
            return self.hotkey_show_at_mouse
        if key == "disable_auto_hide":
            return self.disable_auto_hide
        return default

    def set(self, key, value):
        self.saved[key] = value

    def save(self):
        pass


class _FakeWindow:
    def __init__(self):
        self.width = 700
        self.height = 500
        self.x = 10
        self.y = 20
        self.on_top = False
        self.calls = []

    def move(self, x, y):
        self.calls.append(("move", x, y))

    def show(self):
        self.calls.append(("show",))

    def focus(self):
        self.calls.append(("focus",))

    def hide(self):
        self.calls.append(("hide",))


class _FakeMemeDB:
    def get_by_id(self, meme_id):
        return {"filename": f"meme-{meme_id}.png"}

    def record_use(self, meme_id):
        pass


def _fake_webui(hotkey_show_at_mouse, visible=False):
    from src.webui import WebUI

    ui = WebUI()
    ui._cfg = _FakeConfig(hotkey_show_at_mouse)
    ui._window = _FakeWindow()
    ui._visible = visible
    return ui


def test_config_io(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.set("hotkey", "Ctrl+Shift+X")
    cfg.set("s3_secret_key", "test_secret_123")
    cfg.set("auto_start", True)
    cfg.save()

    cfg2 = Config(tmp_path / "config.json")
    assert cfg2.get("hotkey") == "Ctrl+Shift+X"
    assert cfg2.get("s3_secret_key") == "test_secret_123"
    assert cfg2.get("auto_start")


def test_database_operations(tmp_path):
    db = MemeDB(tmp_path / "test.db")
    mid = db.add_meme("test.png", file_hash="abc", width=100, height=200, tags=["test"])
    assert mid is not None
    assert db.count() == 1
    assert db.get_by_hash("abc") is not None
    results = db.search(keyword="test")
    assert len(results) == 1
    assert not db.is_favorite(mid)
    db.toggle_favorite(mid)
    assert db.is_favorite(mid)
    tags = db.get_meme_tags(mid)
    assert "test" in tags
    db.close()


def test_hotkey_init():
    hk = GlobalHotkey()
    result = hk.register("Ctrl+Alt+N", lambda: None)
    assert result
    hk.unregister()


def test_tray_icon():
    img = _create_default_icon()
    assert img is not None
    assert img.size == (64, 64)
    import io

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    assert len(buf.getvalue()) > 0


def _tray_menu_texts(icon):
    return [i.text for i in icon.menu]


def _stub_pystray_if_headless(monkeypatch):
    """headless CI（无 DISPLAY）导入 pystray 在模块初始化即连 X 失败，注入最小 stub；
    本机（Windows/macOS/有显示的 Linux）直接用真实 pystray"""
    try:
        import pystray  # noqa: F401

        return
    except Exception:
        pass
    import types

    from src import tray as tray_mod

    class FakeMenuItem:
        def __init__(self, text, action, default=False, enabled=True):
            self.text = text
            self.action = action
            self.default = default
            self.enabled = enabled

    class FakeMenu:
        def __init__(self, *items):
            self._items = items

        def __iter__(self):
            return iter(self._items)

    FakeMenu.SEPARATOR = FakeMenuItem(None, None)

    class FakeIcon:
        def __init__(self, name, icon=None, title=None, menu=None):
            self.name = name
            self.icon = icon
            self.title = title
            self.menu = menu

        def run(self):
            pass

        def stop(self):
            pass

    stub = types.ModuleType("pystray")
    stub.MenuItem = FakeMenuItem
    stub.Menu = FakeMenu
    stub.Icon = FakeIcon
    monkeypatch.setitem(sys.modules, "pystray", stub)
    monkeypatch.setattr(tray_mod, "_pystray_available", None)


def test_tray_menu_labels_zh(monkeypatch):
    _stub_pystray_if_headless(monkeypatch)
    from src.tray import TrayManager

    tm = TrayManager(on_show=lambda: None, on_quit=lambda: None)
    assert tm._build_icon(_create_default_icon(), "zh")
    texts = _tray_menu_texts(tm._icon)
    assert "显示/隐藏" in texts
    assert "退出" in texts


def test_tray_menu_labels_en(monkeypatch):
    _stub_pystray_if_headless(monkeypatch)
    from src.tray import TrayManager

    tm = TrayManager(on_show=lambda: None, on_quit=lambda: None)
    assert tm._build_icon(_create_default_icon(), "en")
    texts = _tray_menu_texts(tm._icon)
    assert "Show/Hide" in texts
    assert "Quit" in texts


def test_tray_menu_fallback_to_en(monkeypatch):
    _stub_pystray_if_headless(monkeypatch)
    from src import tray as tray_mod

    calls = []

    def fake_build(self, image, lang):
        calls.append(lang)
        if lang == "zh":
            return False
        self._icon = None
        self._lang = lang
        return True

    monkeypatch.setattr(tray_mod.TrayManager, "_build_icon", fake_build)
    tm = tray_mod.TrayManager()
    assert tm.start() is True
    tm.stop()
    assert calls == ["zh", "en"]
    assert tm._lang == "en"


def test_crypto():
    secrets = ["my_secret_key", "AKID1234567890", "s3cr3t!@#$%"]
    for s in secrets:
        enc = encrypt_data(s)
        dec = decrypt_data(enc)
        assert dec == s


def test_clipboard():
    result = copy_text("test")
    assert isinstance(result, bool)
    icon_path = (
        Path(__file__).resolve().parent.parent / "src" / "resources" / "icon.png"
    )
    if icon_path.exists():
        result = copy_image_to_clipboard(str(icon_path))
        assert isinstance(result, bool)


def test_webui_import():
    from src.webui import JsApi, WebUI

    w = WebUI()
    assert w._port > 0
    assert w._window is None
    assert not w.is_visible
    assert hasattr(w, "toggle_safe")
    assert hasattr(w, "show")
    assert hasattr(w, "hide")
    # JsApi
    api = JsApi(w)
    assert hasattr(api, "search_memes")
    assert hasattr(api, "get_tags")
    assert hasattr(api, "copy_meme")
    assert hasattr(api, "import_memes")


def test_find_hotkey_window_position_candidate_order():
    from src.webui import _find_hotkey_window_position

    work_area = (0, 0, 100, 100)
    assert _find_hotkey_window_position((10, 10), work_area, 30, 20) == (10, 10)
    assert _find_hotkey_window_position((80, 10), work_area, 30, 20) == (70, 10)
    assert _find_hotkey_window_position((10, 90), work_area, 30, 20) == (10, 80)
    assert _find_hotkey_window_position((80, 90), work_area, 30, 20) == (70, 80)


def test_find_hotkey_window_position_edge_equality_allowed():
    from src.webui import _find_hotkey_window_position

    assert _find_hotkey_window_position((70, 80), (0, 0, 100, 100), 30, 20) == (
        70,
        80,
    )


def test_find_hotkey_window_position_none_when_window_cannot_fit():
    from src.webui import _find_hotkey_window_position

    work_area = (-100, -50, 100, 50)
    assert _find_hotkey_window_position((0, 0), work_area, 201, 50) is None
    assert _find_hotkey_window_position((0, 0), work_area, 100, 101) is None


def test_toggle_hotkey_safe_moves_then_shows_hidden_window(monkeypatch):
    ui = _fake_webui(True)
    monkeypatch.setattr(ui, "_get_hotkey_window_position", lambda: (40, 50))

    ui.toggle_hotkey_safe()

    assert ui._window.calls == [("move", 40, 50), ("show",), ("focus",)]
    assert ui._visible


def test_hide_clears_pending_hide():
    ui = _fake_webui(True)
    ui.toggle_hotkey_safe()
    ui.schedule_hide()

    ui.hide()

    assert not ui._pending_hide


def test_tray_toggle_show_clears_pending_hide():
    ui = _fake_webui(True)
    ui._pending_hide = True

    ui.toggle_safe()

    assert ui._visible
    assert not ui._pending_hide


def test_ordinary_show_clears_pending_hide():
    ui = _fake_webui(True)
    ui._pending_hide = True

    ui.show()

    assert not ui._pending_hide


def test_schedule_hide_hides_when_auto_hide_enabled():
    ui = _fake_webui(True, visible=True)
    ui.schedule_hide()
    ui._process_pending_hide()
    assert ui._visible is False

    ui = _fake_webui(True)
    ui.schedule_hide()
    ui._process_pending_hide()
    assert ui._visible is False


def test_schedule_hide_respects_disable_auto_hide():
    ui = _fake_webui(True)
    ui._cfg.disable_auto_hide = True
    ui.toggle_hotkey_safe()
    assert ui.schedule_hide() is False
    ui._process_pending_hide()
    assert ui._visible is True


def test_toggle_hotkey_safe_hides_visible_window_without_placement(monkeypatch):
    from unittest.mock import Mock

    ui = _fake_webui(True, visible=True)
    monkeypatch.setattr(ui, "_is_main_window_foreground", lambda: True)
    get_position = Mock(return_value=None)
    monkeypatch.setattr(ui, "_get_hotkey_window_position", get_position)

    ui.toggle_hotkey_safe()

    get_position.assert_not_called()
    assert ui._window.calls == [("hide",)]
    assert not ui._visible


def test_toggle_hotkey_safe_activates_visible_background_window(monkeypatch):
    from unittest.mock import Mock

    ui = _fake_webui(True, visible=True)
    ui._pending_hide = True
    monkeypatch.setattr(ui, "_is_main_window_foreground", lambda: False)
    get_position = Mock(return_value=None)
    monkeypatch.setattr(ui, "_get_hotkey_window_position", get_position)

    ui.toggle_hotkey_safe()

    get_position.assert_not_called()
    assert ui._window.calls == [("show",), ("focus",)]
    assert ui._visible
    assert not ui._pending_hide
    assert ui.schedule_hide() is True


def test_toggle_hotkey_safe_uses_initial_foreground_result(monkeypatch):
    from unittest.mock import Mock

    ui = _fake_webui(True, visible=True)
    foreground = Mock(return_value=True)
    monkeypatch.setattr(ui, "_is_main_window_foreground", foreground)

    ui.toggle_hotkey_safe()

    foreground.assert_called_once_with()
    assert ui._window.calls == [("hide",)]
    assert not ui._visible


def test_toggle_hotkey_safe_disabled_shows_without_placement(monkeypatch):
    from unittest.mock import Mock

    ui = _fake_webui(False)
    get_position = Mock()
    monkeypatch.setattr(ui, "_get_hotkey_window_position", get_position)

    ui.toggle_hotkey_safe()

    get_position.assert_not_called()
    assert ui._window.calls == [("show",), ("focus",)]
    assert ui._visible


def test_toggle_hotkey_safe_placement_exception_still_shows(monkeypatch):
    ui = _fake_webui(True)

    def fail_placement():
        raise RuntimeError("placement unavailable")

    monkeypatch.setattr(ui, "_get_hotkey_window_position", fail_placement)

    ui.toggle_hotkey_safe()

    assert ui._window.calls == [("show",), ("focus",)]
    assert ui._visible


def test_successful_native_drag_respects_auto_hide_setting(monkeypatch):
    import src.native_drag as native_drag
    from src.webui import JsApi

    ui = _fake_webui(True)
    ui._api = JsApi(ui)
    ui._api._db = _FakeMemeDB()
    monkeypatch.setattr(ui._api, "_find_meme_file", lambda filename: filename)
    monkeypatch.setattr(native_drag, "start_native_drag", lambda path: True)
    monkeypatch.setattr(ui, "_run_on_gui", lambda delay, func: func())

    ui.show()
    assert ui._api.start_native_drag(1)
    assert ui._visible is False

    ui._cfg.disable_auto_hide = True
    ui.show()
    assert ui._api.start_native_drag(1)
    assert ui._visible is True


def test_successful_copy_respects_auto_hide_setting(monkeypatch):
    import src.webui as webui_module
    from src.webui import JsApi

    ui = _fake_webui(True)
    ui._api = JsApi(ui)
    ui._api._db = _FakeMemeDB()
    monkeypatch.setattr(ui._api, "_find_meme_file", lambda filename: filename)
    monkeypatch.setattr(webui_module, "copy_image_to_clipboard", lambda path: True)
    monkeypatch.setattr(ui, "_run_on_gui", lambda delay, func: func())

    ui.show()
    result = ui._api.copy_meme(1)
    assert result["ok"]
    assert result["status"] == "copied"
    assert ui._visible is False

    ui._cfg.disable_auto_hide = True
    ui.show()
    assert ui._api.copy_meme(1)
    assert ui._visible is True


def _start_fake_webui(monkeypatch, silent_start):
    import types

    import src.webui as webui_module

    created = []

    def create_window(*args, **kwargs):
        window = _FakeWindow()
        created.append((window, kwargs))
        return window

    monkeypatch.setattr(webui_module, "HAS_WEBVIEW", True)
    monkeypatch.setattr(webui_module, "HAS_BOTTLE", True)
    monkeypatch.setattr(
        webui_module,
        "webview",
        types.SimpleNamespace(
            create_window=create_window,
            start=lambda **kwargs: None,
        ),
    )
    monkeypatch.setattr(webui_module.time, "sleep", lambda _: None)

    from src.webui import WebUI

    ui = WebUI(silent_start=silent_start)
    ui._cfg = _FakeConfig(True)
    monkeypatch.setattr(ui, "_setup_bottle", lambda: None)
    monkeypatch.setattr(ui, "_init_lan", lambda: None)
    assert ui.start()
    return ui, created


def test_webui_start_normal_visibility_hides_without_placement(monkeypatch):
    ui, created = _start_fake_webui(monkeypatch, silent_start=False)
    assert created[0][1]["hidden"] is False
    assert created[0][1]["width"] == 960
    assert created[0][1]["height"] == 640
    assert ui._visible is True
    monkeypatch.setattr(ui, "_is_main_window_foreground", lambda: True)

    def fail_if_called():
        raise AssertionError("visible hotkey toggle must not calculate placement")

    monkeypatch.setattr(ui, "_get_hotkey_window_position", fail_if_called)
    ui.toggle_hotkey_safe()

    assert ui._window.calls == [("hide",)]
    assert ui._visible is False


def test_webui_start_silent_visibility_allows_hotkey_placement(monkeypatch):
    ui, created = _start_fake_webui(monkeypatch, silent_start=True)
    assert created[0][1]["hidden"] is True
    assert ui._visible is False
    monkeypatch.setattr(ui, "_get_hotkey_window_position", lambda: (40, 50))

    ui.toggle_hotkey_safe()

    assert ui._window.calls == [("move", 40, 50), ("show",), ("focus",)]
    assert ui._visible is True


def test_app_routes_hotkey_and_tray_to_separate_zero_argument_methods():
    import inspect

    from src.main import OhMyMemeApp

    class FakeWebUI:
        def __init__(self):
            self.calls = []

        def toggle_hotkey_safe(self):
            self.calls.append("hotkey")

        def toggle_safe(self):
            self.calls.append("tray")

    app = OhMyMemeApp.__new__(OhMyMemeApp)
    app._webui = FakeWebUI()
    app._toggle_busy = False
    app._toggle_started_at = 0.0
    app._toggle_lock = threading.Lock()

    app._on_hotkey()
    _wait_calls(app._webui, 1)
    assert app._webui.calls == ["hotkey"]

    app._on_tray_show()
    _wait_calls(app._webui, 2)

    assert app._webui.calls == ["hotkey", "tray"]
    assert len(inspect.signature(app._on_hotkey).parameters) == 0
    assert len(inspect.signature(app._on_tray_show).parameters) == 0


def test_webui_html_exists():
    from src.webui import HTML_DIR

    assert HTML_DIR.exists()
    assert (HTML_DIR / "index.html").exists()
    html = (HTML_DIR / "index.html").read_text(encoding="utf-8")
    assert "OhMyMeme" in html
    assert "search" in html
    # 前端样式/脚本已从 HTML 拆分为独立静态文件
    assert (HTML_DIR / "index.css").exists()
    assert (HTML_DIR / "index.js").exists()
    assert (HTML_DIR / "settings.html").exists()
    assert 'src="/index.js"' in html
    assert 'href="/index.css"' in html
    shell = (HTML_DIR / "settings.html").read_text(encoding="utf-8")
    assert 'src="/dist/ohmymeme.js"' in shell
    assert 'id="settings-mount"' in shell
    assert "<!-- plugin-sections -->" in shell
    settings_html = _SETTINGS_BODY.read_text(encoding="utf-8")
    assert 'id="s-hotkey-show-at-mouse"' in settings_html
    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert settings_js.count("s.hotkey_show_at_mouse === true") == 2
    assert "hotkey_show_at_mouse," in settings_js


def test_manifest_include_tags_settings_contract():
    """设置页「将标签写入同步清单」开关（HTML 复选框 + JS 读写 + 后端配置键）"""
    from src.config import Config
    from src.webui import HTML_DIR, SettingsApi

    assert Config.DEFAULTS.get("manifest_include_tags") is True
    settings_html = _SETTINGS_BODY.read_text(encoding="utf-8")
    assert 'id="s-manifest-include-tags"' in settings_html
    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert "s.manifest_include_tags !== false" in settings_js
    assert "manifest_include_tags," in settings_js
    import inspect

    src = inspect.getsource(SettingsApi.get_settings)
    assert '"manifest_include_tags"' in src
    reset_src = inspect.getsource(SettingsApi.reset_settings)
    assert '"manifest_include_tags": True' in reset_src


def test_manifest_include_favorites_settings_contract():
    """设置页「将收藏夹写入同步清单」开关（HTML 复选框 + JS 读写 + 后端配置键）"""
    from src.config import Config
    from src.webui import HTML_DIR, SettingsApi

    assert Config.DEFAULTS.get("manifest_include_favorites") is True
    settings_html = _SETTINGS_BODY.read_text(encoding="utf-8")
    assert 'id="s-manifest-include-favorites"' in settings_html
    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert "s.manifest_include_favorites !== false" in settings_js
    assert "manifest_include_favorites," in settings_js
    import inspect

    src = inspect.getsource(SettingsApi.get_settings)
    assert '"manifest_include_favorites"' in src
    reset_src = inspect.getsource(SettingsApi.reset_settings)
    assert '"manifest_include_favorites": True' in reset_src


def test_manifest_include_collections_settings_contract():
    """设置页「将分组写入同步清单」开关（HTML + JS 读写 + 后端配置键 + 关闭确认）"""
    import inspect

    from src.config import Config
    from src.webui import SettingsApi

    assert Config.DEFAULTS.get("manifest_include_collections") is True
    settings_html = _SETTINGS_BODY.read_text(encoding="utf-8")
    assert 'id="s-manifest-include-collections"' in settings_html
    assert "confirmManifestToggle(this, '分组')" in settings_html
    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert "s.manifest_include_collections !== false" in settings_js
    assert "manifest_include_collections:" in settings_js
    assert "关闭后将无法云同步" in settings_js
    src = inspect.getsource(SettingsApi.get_settings)
    assert '"manifest_include_collections"' in src
    reset_src = inspect.getsource(SettingsApi.reset_settings)
    assert '"manifest_include_collections": True' in reset_src


def test_webdav_allow_insecure_settings_contract():
    """WebDAV 自签名证书开关 + 测试连接确认分支（HTML + JS + 后端配置键）"""
    import inspect

    from src.config import Config
    from src.webui import SettingsApi

    assert Config.DEFAULTS.get("webdav_allow_insecure") is False
    settings_html = _SETTINGS_BODY.read_text(encoding="utf-8")
    assert 'id="s-webdav-insecure"' in settings_html
    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert "WEBDAV_SSL_UNTRUSTED" in settings_js
    assert "继续使用" in settings_js
    assert "webdav_allow_insecure" in settings_js
    src = inspect.getsource(SettingsApi.get_settings)
    assert '"webdav_allow_insecure"' in src
    reset_src = inspect.getsource(SettingsApi.reset_settings)
    assert '"webdav_allow_insecure": False' in reset_src


def test_copy_mode_4_settings_contract():
    """复制处理默认仅改后缀为 GIF（HTML 选项 + JS 默认 + 后端默认 + 转化函数）"""
    import inspect

    from src.clipboard_util import convert_image_mode_4
    from src.config import Config
    from src.webui import JsApi, SettingsApi

    assert Config.DEFAULTS.get("copy_resize_mode") == 4
    settings_html = _SETTINGS_BODY.read_text(encoding="utf-8")
    assert '<option value="4">仅修改后缀为 GIF' in settings_html
    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert "s.copy_resize_mode ?? 4" in settings_js
    assert "case 4:" in inspect.getsource(JsApi.copy_meme)
    assert "resize_mode != 4" in inspect.getsource(JsApi.copy_meme)
    assert "convert_image_mode_4" in inspect.getsource(JsApi.copy_meme)
    assert callable(convert_image_mode_4)
    assert '"copy_resize_mode": int(d.get("copy_resize_mode", 4) or 0)' in (
        inspect.getsource(SettingsApi.get_settings)
    )


def test_cloud_thumb_auto_push_settings_contract():
    """设置页「启动时自动补传缺失的云端缩略图」开关（HTML 复选框 + JS 读写 + 后端配置键）"""
    import inspect

    from src.config import Config
    from src.webui import HTML_DIR, SettingsApi

    assert Config.DEFAULTS.get("cloud_direct") is True
    assert Config.DEFAULTS.get("cloud_thumb_auto_push") is True
    settings_html = _SETTINGS_BODY.read_text(encoding="utf-8")
    assert 'id="s-cloud-thumb-push"' in settings_html
    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert "s.cloud_thumb_auto_push !== false" in settings_js
    assert "cloud_thumb_auto_push:" in settings_js
    src = inspect.getsource(SettingsApi.get_settings)
    assert '"cloud_thumb_auto_push"' in src
    reset_src = inspect.getsource(SettingsApi.reset_settings)
    assert '"cloud_thumb_auto_push": True' in reset_src
    assert '"cloud_direct": True' in reset_src


def test_disable_auto_hide_settings_contract():
    """设置页「关闭自动隐藏」开关（HTML 复选框 + JS 读写 + 后端配置键）"""
    import inspect

    from src.config import Config
    from src.webui import HTML_DIR, SettingsApi

    assert Config.DEFAULTS.get("disable_auto_hide") is False
    settings_html = _SETTINGS_BODY.read_text(encoding="utf-8")
    assert 'id="s-disable-auto-hide"' in settings_html
    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert settings_js.count("s.disable_auto_hide === true") == 2
    assert "disable_auto_hide," in settings_js
    src = inspect.getsource(SettingsApi.get_settings)
    assert '"disable_auto_hide"' in src
    reset_src = inspect.getsource(SettingsApi.reset_settings)
    assert '"disable_auto_hide": False' in reset_src


def test_window_resize_settings_contract():
    """设置页「允许调整窗口大小」开关（HTML 复选框 + JS 读写 + 8 向边框拖拽 + resize API）"""
    import inspect

    from src.config import Config
    from src.webui import HTML_DIR, JsApi, SettingsApi, WebUI

    assert Config.DEFAULTS.get("window_resize_enabled") is False
    assert Config.DEFAULTS.get("settings_window_width") == 0
    settings_html = _SETTINGS_BODY.read_text(encoding="utf-8")
    assert 'id="s-window-resize"' in settings_html
    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert "s.window_resize_enabled === true" in settings_js
    assert "window_resize_enabled," in settings_js
    assert "applyWindowResizeHandles" in settings_js
    vue_dir = HTML_DIR.parent / "vue-src"
    main_css = (vue_dir / "style.css").read_text(encoding="utf-8")
    assert "win-resize-handle" in main_css
    app_vue = (vue_dir / "App.vue").read_text(encoding="utf-8")
    assert "win-resize-layer" in app_vue
    assert "syncWinResizeHandles" in app_vue
    src = inspect.getsource(SettingsApi.get_settings)
    assert '"window_resize_enabled"' in src
    reset_src = inspect.getsource(SettingsApi.reset_settings)
    assert '"window_resize_enabled": False' in reset_src
    js_src = inspect.getsource(JsApi.get_settings)
    assert '"window_resize_enabled"' in js_src
    assert "window_resize_enabled" in inspect.getsource(JsApi.get_init_data)
    assert hasattr(JsApi, "resize_window")
    assert hasattr(SettingsApi, "resize_window")
    assert hasattr(SettingsApi, "reset_main_window_size")
    assert "resetMainWindowSize()" in settings_html
    assert "reset_main_window_size" in settings_js
    assert hasattr(SettingsApi, "plugin_pick_file")
    webui_src = inspect.getsource(WebUI._create_settings_window)
    assert "resizable=True" in webui_src
    assert "settings_window_width" in inspect.getsource(
        WebUI._save_settings_window_size
    )


def test_agreement_marker_roundtrip():
    """用户协议同意标记（与首次环境检测相同的标记文件模式）：accept 写入 / is_file 判定"""
    import json
    import tempfile

    from src.env_check import accept_agreement, agreement_accepted

    with tempfile.TemporaryDirectory(prefix="ohmm_agree_") as d:
        p = Path(d) / "agreement.json"
        assert not agreement_accepted(p)
        accept_agreement(p)
        assert agreement_accepted(p)
        data = json.loads(p.read_text(encoding="utf-8"))
        assert "time" in data


def test_user_agreement_contract():
    """首次运行用户协议弹窗：get_init_data 字段 + accept_agreement API + 前端组件静态契约"""
    import inspect

    from src.webui import HTML_DIR, JsApi

    assert "agreement_required" in inspect.getsource(JsApi.get_init_data)
    assert hasattr(JsApi, "accept_agreement")
    vue_dir = HTML_DIR.parent / "vue-src"
    comp = (vue_dir / "components" / "UserAgreement.vue").read_text(encoding="utf-8")
    assert "我已阅读" in comp
    assert "《用户协议》" in comp
    assert "《隐私策略》" in comp
    assert "开始使用" in comp
    assert "docs/user_agreement.md" in comp
    assert "docs/privacy.md" in comp
    assert "open_url" in comp
    assert "accept_agreement" in comp
    app_vue = (vue_dir / "App.vue").read_text(encoding="utf-8")
    assert "agreementRequired" in app_vue
    assert "UserAgreement" in app_vue
    use_memes = (vue_dir / "composables" / "useMemes.ts").read_text(encoding="utf-8")
    assert "agreement_required" in use_memes


def test_resize_window_api_clamps():
    """resize_window 尺寸钳制（主窗 480-8000x360-6000，设置窗 600-8000x480-6000）"""
    from src.webui import JsApi, SettingsApi

    class FakeWin:
        def __init__(self):
            self.size = None

        def resize(self, w, h):
            self.size = (w, h)

    class FakeWebui:
        pass

    fw = FakeWebui()
    fw._window = FakeWin()
    api = JsApi.__new__(JsApi)
    api._webui = fw
    api.resize_window(100, 50)
    assert fw._window.size == (480, 360)
    api.resize_window(99999, 99999)
    assert fw._window.size == (8000, 6000)
    api.resize_window(1280, 800)
    assert fw._window.size == (1280, 800)

    fw2 = FakeWebui()
    fw2._settings_window = FakeWin()
    sa = SettingsApi.__new__(SettingsApi)
    sa._webui = fw2
    sa.resize_window(100, 50, False)
    assert fw2._settings_window.size == (600, 480)
    sa.resize_window(99999, 99999, False)
    assert fw2._settings_window.size == (8000, 6000)
    sa.resize_window(720, 560, False)
    assert fw2._settings_window.size == (720, 560)


class _FakeEvent:
    """pywebview Event 替身：支持 += 订阅、is_set() 与手动触发"""

    def __init__(self):
        self.handlers = []
        self._fired = False

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def is_set(self):
        return self._fired

    def fire(self):
        self._fired = True
        for handler in list(self.handlers):
            handler()


class _FakeEvtWindow:
    def __init__(self):
        self.events = SimpleNamespace(shown=_FakeEvent(), minimized=_FakeEvent())
        self.resized = []
        self.fail_times = 0
        self.width = 0
        self.height = 0
        self.x = 0
        self.y = 0

    def resize(self, w, h):
        if self.fail_times:
            self.fail_times -= 1
            raise RuntimeError("boom")
        self.width, self.height = int(w), int(h)
        self.resized.append((int(w), int(h)))

    def show(self):
        pass

    def focus(self):
        pass

    def restore(self):
        pass


class _FakeCfg:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.saves = 0

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value

    def save(self):
        self.saves += 1


def _make_webui(window, monkeypatch, size=(960, 640), visible=True):
    from src import webui as webui_module

    ui = webui_module.WebUI.__new__(webui_module.WebUI)
    ui._window = window
    ui._visible = visible
    ui._cfg = _FakeCfg()
    ui._size_fitted = False
    ui._settings_fitted_window = None
    ui._settings_target_size = None
    ui._settings_window = None
    ui._port = 1234
    ui._settings_api = None
    monkeypatch.setattr(webui_module.WebUI, "_resolve_window_size", lambda self: size)
    monkeypatch.setattr(
        webui_module.WebUI, "_ensure_window_on_screen", lambda self, win=None: None
    )
    return ui


def test_window_shown_fits_once(monkeypatch):
    """shown 触发时按目标尺寸补一次；后端重复触发 shown 不得再改尺寸"""
    win = _FakeEvtWindow()
    ui = _make_webui(win, monkeypatch, size=(800, 500))

    ui._bind_window_events()
    assert win.resized == []

    win.events.shown.fire()
    assert win.resized == [(800, 500)]

    win.events.shown.fire()  # 用户拖过尺寸后再 show，不该被重置回建窗尺寸
    assert win.resized == [(800, 500)]


def test_fit_retries_after_transient_failure(monkeypatch):
    """resize 抛错时不置位，下次调用继续尝试"""
    win = _FakeEvtWindow()
    win.fail_times = 1
    ui = _make_webui(win, monkeypatch, size=(800, 500))

    ui._fit_main_window_size()
    assert ui._size_fitted is False
    assert win.resized == []

    ui._fit_main_window_size()
    assert ui._size_fitted is True
    assert win.resized == [(800, 500)]


def test_save_window_position_skips_size_when_not_fitted(monkeypatch):
    """未校正时不得写尺寸（量到的是被边框吃掉的值），但坐标照常保存"""
    win = _FakeEvtWindow()
    win.width, win.height = 944, 601
    win.x, win.y = 100, 200
    ui = _make_webui(win, monkeypatch, size=(960, 640))
    ui._cfg.values["window_width"] = 960
    ui._cfg.values["window_height"] = 640

    ui._save_window_position()

    assert ui._cfg.values["window_width"] == 960  # 没被 944 覆盖
    assert ui._cfg.values["window_height"] == 640
    assert ui._cfg.values["window_x"] == 100
    assert ui._cfg.values["window_y"] == 200
    assert ui._cfg.saves == 1


def test_save_window_position_writes_size_after_fit(monkeypatch):
    """校正成功后再保存，写入的是校正后的尺寸"""
    win = _FakeEvtWindow()
    win.x, win.y = 10, 20
    ui = _make_webui(win, monkeypatch, size=(960, 640))

    assert ui._fit_main_window_size() is True
    ui._save_window_position()

    assert ui._cfg.values["window_width"] == 960
    assert ui._cfg.values["window_height"] == 640


def test_save_settings_window_size_skips_when_not_fitted(monkeypatch):
    """设置窗未校正时不写尺寸，校正后再写（用户拖过的尺寸照常保存）"""
    created = _patch_create_window(monkeypatch)
    ui = _make_webui(_FakeEvtWindow(), monkeypatch)
    ui._cfg = _FakeCfg({})

    assert ui._create_settings_window() is True
    win = created["win"]
    win.width, win.height = 704, 521

    ui._save_settings_window_size()
    assert "settings_window_width" not in ui._cfg.values

    win.events.shown.fire()  # 校正 → 720x560
    win.width, win.height = 800, 600  # 用户又拖了一次
    ui._save_settings_window_size()
    assert ui._cfg.values["settings_window_width"] == 800
    assert ui._cfg.values["settings_window_height"] == 600


def test_shown_skips_fit_while_hidden(monkeypatch):
    """静默启动：shown 期间窗口不可见，不能 resize（会弹窗），改为首次显示时补"""
    win = _FakeEvtWindow()
    ui = _make_webui(win, monkeypatch, size=(960, 640), visible=False)

    ui._bind_window_events()
    win.events.shown.fire()
    assert win.resized == []

    ui._visible = True
    ui._show_on_gui()
    assert win.resized == [(960, 640)]


def _patch_create_window(monkeypatch, fire_shown=False):
    from src import webui as webui_module

    created = {}

    def fake_create_window(title, url, **kwargs):
        win = _FakeEvtWindow()
        if fire_shown:
            win.events.shown.fire()  # 显示早于订阅
        created["win"] = win
        created["args"] = kwargs
        return win

    monkeypatch.setattr(webui_module.webview, "create_window", fake_create_window)
    return created


def test_settings_window_shown_fits_target(monkeypatch):
    """设置窗口：shown 触发后按建窗尺寸补一次，且只补一次"""
    created = _patch_create_window(monkeypatch)
    ui = _make_webui(_FakeEvtWindow(), monkeypatch)
    ui._cfg = _FakeCfg({"settings_window_width": 0, "settings_window_height": 0})

    assert ui._create_settings_window() is True
    win = created["win"]
    assert (created["args"]["width"], created["args"]["height"]) == (720, 560)
    assert win.resized == []

    win.events.shown.fire()
    assert win.resized == [(720, 560)]

    win.events.shown.fire()
    assert win.resized == [(720, 560)]


def test_settings_window_fits_when_shown_already_fired(monkeypatch):
    """订阅晚于 shown（事件已置位）时立即补做，救回被吃掉边框的尺寸"""
    created = _patch_create_window(monkeypatch, fire_shown=True)
    ui = _make_webui(_FakeEvtWindow(), monkeypatch)
    ui._cfg = _FakeCfg({"settings_window_width": 700, "settings_window_height": 500})

    assert ui._create_settings_window() is True
    assert created["win"].resized == [(700, 500)]


def test_cloud_direct_confirm_buttons_contract():
    """首次配置云端的弹窗按钮为「开启/关闭」（showConfirm 第 3/4 参），Esc/遮罩返回 null 不改动"""
    from src.webui import HTML_DIR

    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert re.search(
        r"'云端直接使用'[\s\S]{0,400}?'开启'\s*,\s*'关闭'", settings_js
    ), "云端直接使用确认弹窗必须用「开启/关闭」按钮"
    show_confirm = re.search(r"function showConfirm\([\s\S]*?\n}", settings_js).group(0)
    assert "okText = '确定'" in show_confirm
    assert "cancelText = '取消'" in show_confirm
    assert "resolve(null)" in show_confirm  # Esc/遮罩 = 不改动


def test_about_links_static_contract():
    """关于页 GitHub/QQ 群外链按钮（HTML 按钮 + JS URL 常量 + open_url 接口）"""
    from src.webui import HTML_DIR

    settings_html = _SETTINGS_BODY.read_text(encoding="utf-8")
    settings_js = _SETTINGS_LEGACY.read_text(encoding="utf-8")
    assert "openAboutUrl('github')" in settings_html
    assert "openAboutUrl('qq')" in settings_html
    assert "https://github.com/OhMyMeme/OhMyMeme" in settings_js
    assert "qm.qq.com/cgi-bin/qm/qr" in settings_js
    assert "api('open_url'" in settings_js


def test_open_url_rejects_non_http():
    """open_url 仅允许 http(s)，file/javascript 等 scheme 一律拒绝"""
    from src.webui import SettingsApi

    assert SettingsApi.open_url(None, "file:///etc/passwd") is False
    assert SettingsApi.open_url(None, "javascript:alert(1)") is False
    assert SettingsApi.open_url(None, "") is False
    assert SettingsApi.open_url(None, None) is False


def test_open_url_dispatches_to_default_browser(monkeypatch):
    """https 链接交给系统默认浏览器打开"""
    import os

    import src.webui as webui_module

    calls = []
    monkeypatch.setattr(webui_module.platform, "system", lambda: "Windows")
    monkeypatch.setattr(os, "startfile", lambda u: calls.append(u), raising=False)
    ok = webui_module.SettingsApi.open_url(None, "https://github.com/OhMyMeme/OhMyMeme")
    assert ok is True
    assert calls == ["https://github.com/OhMyMeme/OhMyMeme"]


def test_wechat_dialog_user_agreement_warning():
    """微信导入对话框须常驻用户协议警告（合规提示，防被删）"""
    from src.webui import HTML_DIR

    html = _SETTINGS_BODY.read_text(encoding="utf-8")
    seg = html.split('id="wechat-config"', 1)
    assert len(seg) == 2
    warn_seg = seg[1].split('id="wechat-progress"', 1)[0]
    assert "该功能可能不符合微信用户协议，请谨慎使用！" in warn_seg


def test_sorting_visual_feedback_static_contract():
    root = Path(__file__).resolve().parent.parent
    index_js = (root / "src" / "webui" / "index.js").read_text(encoding="utf-8")
    index_css = (root / "src" / "webui" / "index.css").read_text(encoding="utf-8")
    initial_state = index_js.split("function ", 1)[0]

    assert re.search(
        r"\bcollections\s*=\s*\[\]", initial_state
    ), "the initial view must initialize without collections"
    assert re.search(
        r"\bactiveCollection\s*=\s*null\b", initial_state
    ), "the initial view must remain the all-memes view"

    grid_wrap = re.search(r"#grid-wrap\s*\{(?:(?!\}).)*?\}", index_css, re.DOTALL)
    assert grid_wrap, "grid wrapper styles must remain locally inspectable"
    assert re.search(r"overflow-y\s*:\s*scroll", grid_wrap.group(0))
    assert re.search(r"overflow-x\s*:\s*hidden", grid_wrap.group(0))

    meme_grid = re.search(r"#meme-grid\s*\{(?:(?!\}).)*?\}", index_css, re.DOTALL)
    assert meme_grid, "meme grid styles must remain locally inspectable"
    grid_padding = re.search(r"padding\s*:\s*([^;]+)", meme_grid.group(0))
    assert grid_padding, "meme grid must reserve space for sorting outlines"
    padding_values = [
        float(value)
        for value in re.findall(r"(?:^|\s)(\d+(?:\.\d+)?)px", grid_padding.group(1))
    ]
    assert len(padding_values) in (1, 2, 3, 4)
    if len(padding_values) == 1:
        padding_top = padding_right = padding_bottom = padding_left = padding_values[0]
    elif len(padding_values) == 2:
        padding_top = padding_bottom = padding_values[0]
        padding_right = padding_left = padding_values[1]
    elif len(padding_values) == 3:
        padding_top, padding_right, padding_bottom = padding_values
        padding_left = padding_right
    else:
        padding_top, padding_right, padding_bottom, padding_left = padding_values
    assert padding_top >= 6
    assert padding_right >= 6
    assert padding_left >= 6
    assert padding_bottom >= 6

    card_rule = re.search(r"\.meme-card\s*\{(?:(?!\}).)*?\}", index_css, re.DOTALL)
    assert card_rule, "meme card base styles must remain locally inspectable"
    assert re.search(r"outline\s*:\s*0\s+solid\s+transparent", card_rule.group(0))
    assert re.search(r"outline-offset\s*:\s*3px", card_rule.group(0))
    transition = re.search(r"transition\s*:\s*([^;]+)", card_rule.group(0))
    assert transition, "meme card transitions must remain locally inspectable"
    transition_value = transition.group(1)
    for property_name in ("transform", "outline-color", "outline-width"):
        assert re.search(rf"\b{property_name}\s+var\(--transition\)", transition_value)

    render_grid = re.search(
        r"function renderGrid\(\)\s*\{(?:(?!\n\}).)*\n\}", index_js, re.DOTALL
    )
    assert render_grid, "renderGrid must remain locally inspectable"
    render_grid_body = render_grid.group(0)
    assert re.search(r"const\s+sortEnabled\s*=\s*canReorderMemes\(\)", render_grid_body)
    remove_sort = re.search(
        r"grid\.classList\.remove\(\s*['\"]sort-enabled['\"]\s*\)",
        render_grid_body,
    )
    clear_grid = re.search(r"grid\.innerHTML\s*=\s*['\"]['\"]", render_grid_body)
    assert remove_sort and clear_grid
    assert remove_sort.start() < clear_grid.start()

    animation = re.search(
        r"requestAnimationFrame\(\s*\(\)\s*=>\s*\{(?P<body>.*?)\}\s*\)\s*;",
        render_grid_body,
        re.DOTALL,
    )
    assert animation, "sorting state must be applied in requestAnimationFrame"
    animation_body = animation.group("body")
    assert re.search(
        r"if\s*\(\s*renderToken\s*!==\s*gridRenderToken\s*\)\s*return\s*;",
        animation_body,
    ), "stale render callbacks must be ignored"
    assert re.search(
        r"grid\.classList\.toggle\(\s*['\"]sort-enabled['\"]\s*,\s*sortEnabled\s*\)",
        animation_body,
    )

    can_reorder = re.search(
        r"function canReorderMemes\(\)\s*\{(?:(?!\n\}).)*\n\}", index_js, re.DOTALL
    )
    assert can_reorder, "sorting eligibility must remain locally inspectable"
    can_reorder_body = can_reorder.group(0)
    assert re.search(
        r"if\s*\(\s*q\s*\|\|\s*activeTags\s*\.\s*size\s*>\s*0\s*\)\s*"
        r"return\s+false\s*;",
        can_reorder_body,
    )
    assert re.search(
        r"if\s*\(\s*!\s*dragSortEnabled\s*\)\s*return\s+false\s*;",
        can_reorder_body,
    )
    assert re.search(
        r"return\s+activeCollection\s*===\s*null\s*\|\|\s*"
        r"activeCollection\s*===\s*-4\s*\|\|\s*"
        r"activeCollection\s*>\s*0\s*;",
        can_reorder_body,
    )
    assert re.search(
        r"activeCollection\s*>\s*0[\s\S]*?api\(\s*['\"]reorder_collection_members['\"]\s*,\s*activeCollection",
        index_js,
    ), "sortable collections must persist their member order through the active collection"
    assert re.search(
        r"api\(\s*['\"]reorder_memes['\"]\s*,\s*memes\.map\([^)]*\.id\s*\)",
        index_js,
    ), "the all-memes view must persist its global order through reorder_memes"

    normal_card_selector = (
        "#meme-grid.sort-enabled .meme-card:not(.folder-card):not(.dragging)"
    )
    sorting_rule = re.search(
        re.escape(normal_card_selector) + r"\s*\{(?:(?!\}).)*?\}",
        index_css,
        re.DOTALL,
    )
    assert (
        sorting_rule
    ), "sorting feedback must target only ordinary, non-dragging cards"
    assert re.search(r"transform\s*:\s*scale\(0\.95\)", sorting_rule.group(0))
    assert re.search(
        r"outline\s*:\s*3px\s+solid\s+var\(--border-light\)", sorting_rule.group(0)
    )
    assert re.search(r"outline-offset\s*:\s*[^;]+", sorting_rule.group(0))

    shake_selector = (
        "#meme-grid.sort-enabled:not(.drag-active) "
        ".meme-card:not(.folder-card):not(.dragging):not(.sort-enter)"
    )
    shake_rule = re.search(
        re.escape(shake_selector) + r"\s*\{(?:(?!\}).)*?\}",
        index_css,
        re.DOTALL,
    )
    assert shake_rule, "sorting shake must exclude drag, FLIP, folder, and entry states"
    assert re.search(r"animation\s*:\s*sort-shake\s+[^;]+", shake_rule.group(0))
    assert "transform" not in shake_rule.group(0), (
        "sorting shake must use the independent rotate property so it cannot replace "
        "drag or FLIP transforms"
    )
    shake_keyframes = re.search(
        r"@keyframes\s+sort-shake\s*\{(?P<body>.*?)\n\}",
        index_css,
        re.DOTALL,
    )
    assert shake_keyframes, "sorting shake must define named keyframes"
    assert re.search(r"rotate\s*:\s*-?0\.75deg", shake_keyframes.group("body"))
    assert re.search(r"rotate\s*:\s*0\.75deg", shake_keyframes.group("body"))
    reduced_motion = re.search(
        r"@media\s*\(prefers-reduced-motion\s*:\s*reduce\)\s*\{(?P<body>.*?)\n\}",
        index_css,
        re.DOTALL,
    )
    assert reduced_motion, "sorting shake must respect reduced-motion preferences"
    assert shake_selector in reduced_motion.group("body")
    assert re.search(r"animation\s*:\s*none", reduced_motion.group("body"))
    assert re.search(r"rotate\s*:\s*0deg", reduced_motion.group("body"))

    toggle_sort = re.search(
        r"function toggleDragSort\(\)\s*\{(?P<body>.*?)\n\}",
        index_js,
        re.DOTALL,
    )
    assert toggle_sort, "toolbar sort toggle must remain locally inspectable"
    toggle_sort_body = toggle_sort.group("body")
    assert re.search(r"if\s*\(\s*dragSortEnabled\s*\)", toggle_sort_body)
    enable_branch = re.search(
        r"if\s*\(\s*dragSortEnabled\s*\)\s*\{(?P<body>.*?)\}",
        toggle_sort_body,
        re.DOTALL,
    )
    assert enable_branch, "enabling sort must have a distinct branch"
    assert re.search(r"refreshMemes\s*\(\s*\)", enable_branch.group("body"))

    disable_branch = toggle_sort_body[enable_branch.end() :]
    assert not re.search(r"refreshMemes\s*\(\s*\)", disable_branch)
    assert not re.search(r"grid\.innerHTML\s*=", disable_branch)
    assert re.search(r"\+\+\s*gridRenderToken", disable_branch)
    disable_animation = re.search(
        r"requestAnimationFrame\(\s*\(\)\s*=>\s*\{(?P<body>.*?)\}\s*\)",
        disable_branch,
        re.DOTALL,
    )
    assert disable_animation, "disabling sort must defer exit feedback removal"
    disable_animation_body = disable_animation.group("body")
    assert re.search(
        r"if\s*\(\s*\w+\s*!==\s*gridRenderToken\s*\|\|\s*dragSortEnabled\s*\)\s*return\s*;",
        disable_animation_body,
    )
    assert re.search(
        r"grid\.classList\.remove\(\s*['\"]sort-enabled['\"]\s*\)",
        disable_animation_body,
    )

    sort_enter_selector = (
        "#meme-grid.sort-enabled .meme-card.sort-enter:not(.folder-card):not(.dragging)"
    )
    sort_enter_rule = re.search(
        re.escape(sort_enter_selector) + r"\s*\{(?:(?!\}).)*?\}",
        index_css,
        re.DOTALL,
    )
    assert (
        sort_enter_rule
    ), "pagination entry feedback must have a matching CSS baseline"
    assert re.search(r"transform\s*:\s*scale\(1\)", sort_enter_rule.group(0))
    assert re.search(r"outline\s*:\s*0\s+solid\s+transparent", sort_enter_rule.group(0))
    assert re.search(r"outline-offset\s*:\s*3px", sort_enter_rule.group(0))

    load_more = re.search(
        r"async function loadMoreMemes\(\)\s*\{.*?\n\}\s*\n\s*"
        r"async function refreshTags",
        index_js,
        re.DOTALL,
    )
    assert load_more, "pagination loader must remain locally inspectable"
    load_more_body = load_more.group(0)
    assert re.search(r"if\s*\(\s*sortEnabled\s*\)\s*cards\.forEach\(", load_more_body)
    assert re.search(
        r"cards\.forEach\(\s*card\s*=>\s*card\.classList\.add\(\s*['\"]sort-enter['\"]\s*\)\s*\)",
        load_more_body,
    )
    assert re.search(
        r"requestAnimationFrame\(\s*\(\)\s*=>\s*\{\s*cards\.forEach\(\s*card\s*=>\s*card\.classList\.remove\(\s*['\"]sort-enter['\"]\s*\)\s*\)\s*;?\s*\}\s*\)",
        load_more_body,
        re.DOTALL,
    )
    layout_read = (
        r"(?:getBoundingClientRect\(\)|offset(?:Width|Height)|client(?:Width|Height))"
    )
    pagination_append = re.search(
        r"cards\.forEach\(\s*card\s*=>\s*grid\.appendChild\(\s*card\s*\)\s*\)",
        load_more_body,
    )
    pagination_animation = re.search(r"requestAnimationFrame\(", load_more_body)
    assert pagination_append and pagination_animation
    assert re.search(
        layout_read,
        load_more_body[pagination_append.end() : pagination_animation.start()],
    ), "pagination sort baseline must commit layout before requestAnimationFrame"

    drag_scales = [
        float(scale)
        for scale in re.findall(
            r"d\.card\.style\.transform\s*=\s*['\"][^'\"]*?translate\([^)]*\)\s*"
            r"scale\((0?\.\d+)\)",
            index_js,
        )
    ]
    assert drag_scales == [0.90, 0.90]
    assert re.search(
        r"c\.style\.transform\s*=\s*[^;]+?scale\(0\.95\)",
        index_js,
    ), "FLIP displacement must preserve the sorting-mode baseline scale"
    assert not re.search(r"scale\([^)]*\)\s*scale\(", index_js)
    assert (
        "#meme-grid.drag-active .meme-card:not(.folder-card):not(.dragging)"
        in index_css
    )

    grid_metrics = re.search(
        r"function gridMetrics\(\)\s*\{(?:(?!\n\}).)*\n\}", index_js, re.DOTALL
    )
    assert grid_metrics, "grid slot metrics must remain locally inspectable"
    assert "offsetWidth" in grid_metrics.group(0)
    assert "offsetHeight" in grid_metrics.group(0), (
        "grid slot geometry must use untransformed layout dimensions so sorting scale "
        "cannot shift drag insertion slots"
    )
    grid_metrics_body = grid_metrics.group(0)
    assert re.search(r"getComputedStyle\(\s*grid\s*\)", grid_metrics_body)
    assert re.search(r"padding(?:Left|Right)", grid_metrics_body)
    assert re.search(
        r"(?:grid\.clientWidth|(?:gRect|gridRect)\.width)\s*-\s*"
        r"[^;]*padding(?:Left|left)[^;]*padding(?:Right|right)",
        grid_metrics_body,
    ), "grid columns must use usable width after computed horizontal padding"

    grid_slot = re.search(
        r"function gridSlotIndex\(x, y\)\s*\{(?:(?!\n\}).)*\n\}",
        index_js,
        re.DOTALL,
    )
    assert grid_slot, "grid slot index must remain locally inspectable"
    grid_slot_body = grid_slot.group(0)
    assert "originX" in grid_metrics_body and "originY" in grid_metrics_body
    assert re.search(r"x\s*-\s*originX", grid_slot_body)
    assert re.search(r"y\s*-\s*originY", grid_slot_body)
    assert not re.search(r"gRect\.left|gRect\.top", grid_slot_body)
    initial_append = re.search(
        r"memes\.forEach\(\s*m\s*=>\s*grid\.appendChild\(\s*renderMemeCard\(\s*m\s*\)\s*\)\s*\)",
        render_grid_body,
    )
    initial_animation = re.search(r"requestAnimationFrame\(", render_grid_body)
    assert initial_append and initial_animation
    assert re.search(
        layout_read,
        render_grid_body[initial_append.end() : initial_animation.start()],
    ), "initial sort baseline must commit layout before requestAnimationFrame"


def test_grid_slot_hit_testing_stays_aligned_when_layout_moves_and_scrolls():
    root = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        ["node", root / "tests" / "fixtures" / "grid_slot_probe.cjs"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "grid slot behavior: PASS"


def test_webui_safe_serve_filename():
    from src.webui import _safe_serve_filename

    for name in ("a.png", "表情.webp", "a b.gif", "abc123.gif"):
        assert _safe_serve_filename(name)
    for name in (
        "../evil.png",
        "..",
        ".",
        "dir/file.png",
        "/etc/passwd",
        "\\win\\x.png",
        "~/x.png",
        "",
        ".hidden",
    ):
        assert not _safe_serve_filename(name)


def test_webui_host_allowed():
    from src.webui import _host_allowed

    assert _host_allowed("127.0.0.1", 12345)
    assert _host_allowed("127.0.0.1:12345", 12345)
    assert _host_allowed("localhost:12345", 12345)
    assert not _host_allowed("evil.example.com", 12345)
    assert not _host_allowed("evil.example.com:12345", 12345)
    assert not _host_allowed("127.0.0.1:9999", 12345)
    assert not _host_allowed("", 12345)


def test_storage_dir_validation(tmp_path):
    from src.webui import _storage_dir_validation

    old = tmp_path / "old"
    old.mkdir()
    (old / "sub").mkdir()
    assert _storage_dir_validation(None, str(old))[0] is False
    assert _storage_dir_validation("", str(old))[0] is False
    assert _storage_dir_validation("rel/path", str(old))[0] is False
    assert _storage_dir_validation(str(old), str(old))[0] is False
    assert _storage_dir_validation(str(old / "sub"), str(old))[0] is False
    assert _storage_dir_validation(str(tmp_path), str(old))[0] is False
    assert _storage_dir_validation(str(tmp_path / "new"), str(old))[0] is True

    data = tmp_path / "data"
    assert _storage_dir_validation(str(data), str(old), (data,))[0] is False
    assert _storage_dir_validation(str(data / "x"), str(old), (data,))[0] is False
    assert _storage_dir_validation(str(tmp_path), str(old), (data,))[0] is False
    assert _storage_dir_validation(str(tmp_path / "ok"), str(old), (data,))[0] is True


def test_theme_html_uses_saved_theme_before_scripts():
    from src.webui import _theme_html

    html = '<html lang="zh-CN"><head></head><body></body></html>'
    light = _theme_html(html, "light")
    assert 'data-theme="light"' in light
    assert "background:#f8fafc;color-scheme:light" in light
    assert 'lang="zh-CN"' in light
    for value in ("dark", None, "<script>alert(1)</script>"):
        dark = _theme_html(html, value)
        assert 'data-theme="dark"' in dark
        assert "background:#0d0d0f;color-scheme:dark" in dark
        assert "<script>" not in dark


def test_theme_settings_persist_refresh_and_reset(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import src.platform_util as platform_util
    import src.webui as webui

    monkeypatch.setattr(platform_util, "is_auto_start_enabled", lambda: False)
    monkeypatch.setattr(platform_util, "set_auto_start", lambda enabled: None)
    monkeypatch.setattr(webui, "_cloud_reset", lambda: None)
    window = Mock()
    monkeypatch.setattr(
        webui, "webview", SimpleNamespace(windows=[window]), raising=False
    )
    cfg = Config(tmp_path / "config.json")
    main = webui.JsApi.__new__(webui.JsApi)
    main._cfg = cfg
    settings = webui.SettingsApi.__new__(webui.SettingsApi)
    settings._cfg = cfg
    settings._webui = SimpleNamespace(_on_hotkey_change=Mock())
    assert main.get_settings()["theme"] == "dark"
    assert settings.get_settings()["theme"] == "dark"

    assert settings.save_settings({"theme": "light", "hotkey": "Ctrl+Alt+N"}) == {
        "ok": True,
        "theme": "light",
    }
    settings._webui._on_hotkey_change.assert_not_called()
    assert Config(tmp_path / "config.json").get("theme") == "light"
    assert main.get_settings()["theme"] == "light"
    assert settings.get_settings()["theme"] == "light"
    assert '"theme": "light"' in window.evaluate_js.call_args.args[0]

    assert settings.reset_settings()["theme"] == "dark"
    assert Config(tmp_path / "config.json").get("theme") == "dark"
    assert main.get_settings()["theme"] == "dark"


# 两个设置入口均忽略外部档位，重置时仅保留指定配置。
def test_grid_zoom_settings_reset(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import src.platform_util as platform_util
    import src.webui as webui

    monkeypatch.setattr(platform_util, "set_auto_start", lambda enabled: None)
    monkeypatch.setattr(webui, "_cloud_reset", lambda: None)
    monkeypatch.setattr(webui, "webview", SimpleNamespace(windows=[]), raising=False)
    cfg = Config(tmp_path / "config.json")
    cfg.set("guide", "ok")
    cfg.set("cache_dir", str(tmp_path / "cache"))
    for cls in (webui.JsApi, webui.SettingsApi):
        api = cls.__new__(cls)
        api._cfg = cfg
        api._webui = SimpleNamespace(_on_hotkey_change=lambda hotkey: None)
        cfg.set_and_save("grid_zoom", 2)
        api.save_settings({"grid_zoom": 99})
        assert cfg.get("grid_zoom") == 2
        api.reset_settings()
        for current in (cfg, Config(tmp_path / "config.json")):
            assert current.get("grid_zoom") == Config.DEFAULTS["grid_zoom"]
            assert current.get("guide") == "ok"
            assert current.get("cache_dir") == str(tmp_path / "cache")


# 初始化前忽略缩放，保存失败时仅回滚最后一次操作。
def test_grid_zoom_frontend_races():
    script = r"""
const assert = require('assert/strict');
const app = require('fs').readFileSync('src/vue-src/App.vue', 'utf8');
const pending = [], toasts = [], state = {gridZoom: 0};
const context = require('vm').createContext({
  state, clearHoverPreview() {}, showToast: msg => toasts.push(msg),
  api: (method, level) => new Promise(resolve => pending.push({level, resolve})),
});
const code = app.slice(app.indexOf('let savingZoom'), app.indexOf('function onGridWheel'));
require('vm').runInContext(code.replace(': number | null', '').replaceAll(': number', ''), context);
(async () => {
  await context.setGridZoom(1);
  assert.equal(state.gridZoom, 0);
  assert.equal(pending.length, 0);
  state.gridZoom = 2;
  require('vm').runInContext('savedZoom = state.gridZoom', context);
  const first = context.setGridZoom(3);
  await context.setGridZoom(4);
  pending[0].resolve({ok: false});
  await new Promise(setImmediate);
  assert.equal(state.gridZoom, 4);
  assert.equal(pending[1].level, 4);
  pending[1].resolve({ok: true});
  await first;
  assert.equal(toasts.length, 0);
  const reset = context.setGridZoom(0);
  pending[2].resolve(null);
  await reset;
  assert.equal(state.gridZoom, 4);
  assert.equal(toasts.length, 1);
  const beforeReset = context.setGridZoom(3);
  context.resetGridZoom(0);
  pending[3].resolve({ok: true});
  await new Promise(setImmediate);
  assert.equal(pending[4].level, 0);
  pending[4].resolve({ok: false});
  await beforeReset;
  assert.equal(state.gridZoom, 0);
  const beforeNextReset = context.setGridZoom(2);
  context.resetGridZoom(0);
  await context.setGridZoom(1);
  pending[5].resolve({ok: false});
  await new Promise(setImmediate);
  assert.equal(pending[6].level, 1);
  pending[6].resolve({ok: true});
  await beforeNextReset;
  assert.equal(state.gridZoom, 1);
})().catch(e => {console.error(e); process.exitCode = 1});
"""
    subprocess.run(
        ["node", "-e", script],
        cwd=Path(__file__).resolve().parent.parent,
        check=True,
        timeout=30,
    )


# 执行真实前端函数，验证并发保存、失败恢复与刷新乱序。
def test_theme_frontend_races():
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const source = fs.readFileSync('src/vue-src/settings/legacy.js', 'utf8');
const elements = new Proxy({}, {get: (o, k) => o[k] ||= {value: '', checked: false}});
const calls = [], themes = [], toasts = [];
let resolveSave;
const context = vm.createContext({
  console, document: {getElementById: id => elements[id]},
  collectSyncSettings: () => ({}), validateSync: () => true,
  api: (method, values) => {
    calls.push([method, values]);
    return new Promise(resolve => {resolveSave = resolve});
  },
  applyTheme: value => themes.push(value), showToast: value => toasts.push(value),
  applyWindowResizeHandles: () => {}, _lastCloudDirect: false,
  _settingsDirty: true, winResizeEnabled: false,
});
vm.runInContext(source.slice(source.indexOf('let settingsQueue'), source.indexOf('// 打开设置向导')), context);
(async () => {
  elements['s-theme'].value = 'light';
  const first = context.saveSettings();
  elements['s-theme'].value = 'dark';
  const second = context.saveSettings();
  await Promise.resolve();
  assert.equal(calls.length, 1);
  assert.equal(calls[0][1].theme, 'light');
  resolveSave({ok: true, theme: 'light'});
  await first;
  await Promise.resolve();
  assert.equal(calls.length, 2);
  assert.equal(calls[1][1].theme, 'dark');
  resolveSave(null);
  await second;
  assert.deepEqual(themes, ['light']);
  assert.ok(toasts.at(-1).includes('失败'));
  const third = context.saveSettings();
  await Promise.resolve();
  resolveSave({ok: true, theme: 'dark'});
  await third;
  assert.deepEqual(themes, ['light', 'dark']);

  const app = fs.readFileSync('src/vue-src/App.vue', 'utf8');
  let refresh = app.slice(app.indexOf('  let settingsRefreshGen'), app.indexOf('  window.refreshTags ='));
  refresh = refresh.replaceAll(': any', '').replace('(settings?)', '(settings)');
  const pending = [];
  context.window = {pywebview: {api: {get_settings: () => new Promise(r => pending.push(r))}}};
  context.state = {};
  context.syncBadge = {value: null};
  context.search = context.syncWinResizeHandles = () => {};
  vm.runInContext(refresh, context);
  context.window.refreshMemes();
  context.window.refreshMemes();
  pending[1]({theme: 'light'});
  await Promise.resolve();
  pending[0]({theme: 'dark'});
  await Promise.resolve();
  assert.equal(themes.at(-1), 'light');
  context.window.refreshMemes();
  context.window.refreshMemes({theme: 'dark'});
  pending[2]({theme: 'light'});
  await Promise.resolve();
  assert.equal(themes.at(-1), 'dark');
})().catch(e => {console.error(e); process.exitCode = 1});
"""
    result = subprocess.run(
        ["node", "-e", script],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


# Vue 构建缺失时，实际回退路由仍下发已保存的主题。
def test_theme_legacy_route(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import src.webui as webui

    (tmp_path / "index.html").write_text(
        '<html lang="zh"><head></head><body>fallback</body></html>', encoding="utf-8"
    )
    monkeypatch.setattr(webui, "HTML_DIR", tmp_path)
    runner = Mock()
    monkeypatch.setattr(webui.bottle, "run", runner)
    ui = webui.WebUI.__new__(webui.WebUI)
    ui._port = 17853
    ui._cfg = SimpleNamespace(get=lambda key, default=None: "light")
    ui._setup_bottle()
    app = runner.call_args.args[0]
    route = next(route for route in app.routes if route.rule == "/")
    html = route.callback()
    assert 'data-theme="light"' in html
    assert "fallback" in html
    assert webui.bottle.response.content_type == "text/html; charset=utf-8"
