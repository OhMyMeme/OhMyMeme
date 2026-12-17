"""启动流程测试 - pytest风格"""

import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["OHMYMEME_TEST"] = "1"

from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.security.secret_box import decrypt_data, encrypt_data
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.adapters.platform.clipboard import copy_image_to_clipboard, copy_text
from ohmymeme.adapters.platform.hotkey import GlobalHotkey
from ohmymeme.adapters.platform.tray import _create_default_icon

ROOT = Path(__file__).resolve().parent.parent


class _FakeConfig:
    def __init__(self, hotkey_show_at_mouse):
        self.hotkey_show_at_mouse = hotkey_show_at_mouse
        self.disable_auto_hide = False
        self.saved = {}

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


def _fake_webui(hotkey_show_at_mouse, root, visible=False):
    from ohmymeme.composition.container import Container

    container = Container(root)
    ui = container.create_webui()
    ui._cfg = _FakeConfig(hotkey_show_at_mouse)
    ui._window = _FakeWindow()
    ui._visible = visible
    return ui


def test_config_io(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.set("hotkey", "Ctrl+Shift+X")
    cfg.set("auto_start", True)
    cfg.save()

    cfg2 = Config(tmp_path / "config.json")
    assert cfg2.get("hotkey") == "Ctrl+Shift+X"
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


def test_hotkey_init(monkeypatch):
    # 单元只校验注册与注销边界，不安装真实系统热键。
    from types import SimpleNamespace

    keyboard = Mock()
    keyboard.Key.__members__ = {"ctrl": object(), "alt": object()}
    keyboard.HotKey.parse.return_value = [object(), object(), "n"]
    listener = keyboard.Listener.return_value
    listener.is_alive.return_value = True
    listener.stop.side_effect = lambda: setattr(listener.is_alive, "return_value", False)
    monkeypatch.setitem(sys.modules, "pynput", SimpleNamespace(keyboard=keyboard))
    monkeypatch.setattr(sys, "platform", "win32")
    hk = GlobalHotkey()
    try:
        assert hk.register("Ctrl+Alt+N", lambda: None)
        keyboard.HotKey.parse.assert_called_once_with("<ctrl>+<alt>+N")
        listener.start.assert_called_once()
    finally:
        hk.unregister()
    listener.stop.assert_called_once()


def test_tray_icon():
    img = _create_default_icon()
    assert img is not None
    assert img.size == (64, 64)
    import io

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    assert len(buf.getvalue()) > 0


def test_crypto():
    secrets = ["my_secret_key", "AKID1234567890", "s3cr3t!@#$%"]
    for s in secrets:
        enc = encrypt_data(s)
        dec = decrypt_data(enc)
        assert dec == s


def test_clipboard(monkeypatch, tmp_path):
    # 不覆盖用户剪贴板；只验证文本与图片适配器的调用。
    from ohmymeme.adapters.platform import clipboard

    target = Mock()
    monkeypatch.setattr(clipboard, "HAS_PYPERCLIP", True)
    monkeypatch.setattr(clipboard, "pyperclip", target, raising=False)
    result = copy_text("test")
    assert result is True
    target.copy.assert_called_once_with("test")
    image_writer = Mock(return_value=True)
    for name in ("_copy_image_windows", "_copy_image_macos", "_copy_image_linux"):
        monkeypatch.setattr(clipboard, name, image_writer)
    image_path = tmp_path / "fixture.png"
    image_path.write_bytes(b"fixture")
    assert copy_image_to_clipboard(str(image_path)) is True
    image_writer.assert_called_once_with(str(image_path), ".png")


def test_webui_import(tmp_path, request):
    from ohmymeme.composition.container import Container

    container = Container(tmp_path / "app")
    request.addfinalizer(container.close)
    w = container.create_webui()
    assert w._port > 0
    assert w._window is None
    assert not w.is_visible
    assert hasattr(w, "toggle_safe")
    assert hasattr(w, "show")
    assert hasattr(w, "hide")
    # JsApi
    api = w._api
    assert hasattr(api, "search_memes")
    assert hasattr(api, "get_tags")
    assert hasattr(api, "copy_meme")
    assert hasattr(api, "import_memes")


def test_find_hotkey_window_position_candidate_order():
    from ohmymeme.presentation.desktop.window_manager import (
        _find_hotkey_window_position,
    )

    work_area = (0, 0, 100, 100)
    assert _find_hotkey_window_position((10, 10), work_area, 30, 20) == (10, 10)
    assert _find_hotkey_window_position((80, 10), work_area, 30, 20) == (70, 10)
    assert _find_hotkey_window_position((10, 90), work_area, 30, 20) == (10, 80)
    assert _find_hotkey_window_position((80, 90), work_area, 30, 20) == (70, 80)


def test_find_hotkey_window_position_edge_equality_allowed():
    from ohmymeme.presentation.desktop.window_manager import (
        _find_hotkey_window_position,
    )

    assert _find_hotkey_window_position((70, 80), (0, 0, 100, 100), 30, 20) == (
        70,
        80,
    )


def test_find_hotkey_window_position_none_when_window_cannot_fit():
    from ohmymeme.presentation.desktop.window_manager import (
        _find_hotkey_window_position,
    )

    work_area = (-100, -50, 100, 50)
    assert _find_hotkey_window_position((0, 0), work_area, 201, 50) is None
    assert _find_hotkey_window_position((0, 0), work_area, 100, 101) is None


def test_toggle_hotkey_safe_moves_then_shows_hidden_window(monkeypatch, tmp_path):
    ui = _fake_webui(True, tmp_path)
    monkeypatch.setattr(ui, "_get_hotkey_window_position", lambda: (40, 50))

    ui.toggle_hotkey_safe()

    assert ui._window.calls == [("move", 40, 50), ("show",), ("focus",)]
    assert ui._visible
    assert ui._hotkey_session


def test_hide_clears_hotkey_session(tmp_path):
    ui = _fake_webui(True, tmp_path)
    ui.toggle_hotkey_safe()

    ui.hide()

    assert not ui._hotkey_session


def test_tray_toggle_show_does_not_mark_hotkey_session(tmp_path):
    ui = _fake_webui(True, tmp_path)

    ui.toggle_safe()

    assert ui._visible
    assert not ui._hotkey_session


def test_ordinary_show_clears_existing_hotkey_session(tmp_path):
    ui = _fake_webui(True, tmp_path)
    ui.toggle_hotkey_safe()

    ui.show()

    assert not ui._hotkey_session


def test_schedule_hide_only_hides_hotkey_session(tmp_path):
    ui = _fake_webui(True, tmp_path / "visible", visible=True)
    ui.schedule_hide()
    ui._process_pending_hide()
    assert ui._visible is True

    ui = _fake_webui(True, tmp_path / "hidden")
    ui.toggle_hotkey_safe()
    ui.schedule_hide()
    ui._process_pending_hide()
    assert ui._visible is False


def test_disable_auto_hide_preserves_hotkey_session(monkeypatch, tmp_path):
    ui = _fake_webui(False, tmp_path)
    pending = []
    monkeypatch.setattr(
        ui, "_run_on_gui", lambda delay, callback: pending.append(callback)
    )
    ui.toggle_hotkey_safe()
    ui._cfg.disable_auto_hide = True

    assert ui.schedule_hide() is False
    assert not pending
    assert ui._visible is True

    ui._cfg.disable_auto_hide = False
    assert ui.schedule_hide() is True
    pending.pop()()
    assert ui._visible is False


def test_toggle_hotkey_safe_hides_visible_window_without_placement(
    monkeypatch, tmp_path
):
    ui = _fake_webui(True, tmp_path, visible=True)

    def fail_if_called():
        raise AssertionError("visible hotkey toggle must not calculate placement")

    monkeypatch.setattr(ui, "_get_hotkey_window_position", fail_if_called)

    ui.toggle_hotkey_safe()

    assert ui._window.calls == [("hide",)]
    assert not ui._visible


def test_toggle_hotkey_safe_disabled_shows_without_placement(monkeypatch, tmp_path):
    ui = _fake_webui(False, tmp_path)

    def fail_if_called():
        raise AssertionError("disabled placement must not be calculated")

    monkeypatch.setattr(ui, "_get_hotkey_window_position", fail_if_called)

    ui.toggle_hotkey_safe()

    assert ui._window.calls == [("show",), ("focus",)]
    assert ui._visible


def test_toggle_hotkey_safe_placement_exception_still_shows(monkeypatch, tmp_path):
    ui = _fake_webui(True, tmp_path)

    def fail_placement():
        raise RuntimeError("placement unavailable")

    monkeypatch.setattr(ui, "_get_hotkey_window_position", fail_placement)

    ui.toggle_hotkey_safe()

    assert ui._window.calls == [("show",), ("focus",)]
    assert ui._visible


def test_successful_native_drag_requests_hide_only_for_hotkey_session(
    monkeypatch, tmp_path
):
    ui = _fake_webui(True, tmp_path)
    monkeypatch.setattr(
        ui._api._catalog, "get_meme_filename", lambda _meme_id: "meme.png"
    )
    monkeypatch.setattr(
        ui._api._media._actions, "_locate", lambda filename, meme_id: filename
    )
    monkeypatch.setattr(ui._api._media._actions, "_drag", lambda path: True)
    monkeypatch.setattr(ui, "_run_on_gui", lambda delay, func: func())

    ui.show()
    assert ui._api.start_native_drag(1)["data"] is True
    assert ui._visible is True

    ui.hide()
    ui.toggle_hotkey_safe()
    assert ui._api.start_native_drag(1)["data"] is True
    assert ui._visible is False


def test_successful_copy_requests_hide_only_for_hotkey_session(monkeypatch, tmp_path):
    ui = _fake_webui(True, tmp_path)
    monkeypatch.setattr(
        ui._api._catalog, "get_meme_filename", lambda _meme_id: "meme.png"
    )
    monkeypatch.setattr(
        ui._api._media._actions, "_locate", lambda filename, meme_id: filename
    )
    monkeypatch.setattr(ui._api._media._actions, "_clipboard", lambda path: True)
    monkeypatch.setattr(ui, "_run_on_gui", lambda delay, func: func())

    ui.show()
    result = ui._api.copy_meme(1)
    assert result["ok"]
    assert result["data"]["status"] == "copied"
    assert ui._visible is True

    ui.hide()
    ui.toggle_hotkey_safe()
    assert ui._api.copy_meme(1)["data"]["ok"]
    assert ui._visible is False


def _start_fake_webui(monkeypatch, tmp_path, silent_start):
    import types

    import ohmymeme.presentation.desktop.window_manager as webui_module

    created = []

    def create_window(*args, **kwargs):
        window = _FakeWindow()
        window.events = types.SimpleNamespace()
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

    from ohmymeme.composition.container import Container

    ui = Container(tmp_path / "app").create_webui(silent_start=silent_start)
    ui._cfg = _FakeConfig(True)
    monkeypatch.setattr(ui, "_setup_bottle", lambda: None)
    assert ui.start()
    return ui, created


def test_webui_start_normal_visibility_hides_without_placement(monkeypatch, tmp_path):
    ui, created = _start_fake_webui(monkeypatch, tmp_path, silent_start=False)
    assert created[0][1]["hidden"] is False
    assert ui._visible is True

    def fail_if_called():
        raise AssertionError("visible hotkey toggle must not calculate placement")

    monkeypatch.setattr(ui, "_get_hotkey_window_position", fail_if_called)
    ui.toggle_hotkey_safe()

    assert ui._window.calls == [("hide",)]
    assert ui._visible is False


def test_webui_start_silent_visibility_allows_hotkey_placement(monkeypatch, tmp_path):
    ui, created = _start_fake_webui(monkeypatch, tmp_path, silent_start=True)
    assert created[0][1]["hidden"] is True
    assert ui._visible is False
    monkeypatch.setattr(ui, "_get_hotkey_window_position", lambda: (40, 50))

    ui.toggle_hotkey_safe()

    assert ui._window.calls == [("move", 40, 50), ("show",), ("focus",)]
    assert ui._visible is True


def test_app_routes_hotkey_and_tray_to_separate_zero_argument_methods():
    import inspect

    from ohmymeme.composition.app import OhMyMemeApp

    class FakeWebUI:
        def __init__(self):
            self.calls = []

        def request_hotkey_toggle(self):
            self.calls.append("hotkey")

        def request_tray_toggle(self):
            self.calls.append("tray")

    app = OhMyMemeApp.__new__(OhMyMemeApp)
    app._running = True
    app._webui = FakeWebUI()

    app._on_hotkey()
    assert app._webui.calls == ["hotkey"]

    app._on_tray_show()

    assert app._webui.calls == ["hotkey", "tray"]
    assert len(inspect.signature(app._on_hotkey).parameters) == 0
    assert len(inspect.signature(app._on_tray_show).parameters) == 0

    app._running = False
    app._on_hotkey()
    app._on_tray_show()
    assert app._webui.calls == ["hotkey", "tray"]


def test_package_main_is_the_only_bootstrap_callable():
    from ohmymeme.composition.cli import main as package_main

    assert package_main.__module__ == "ohmymeme.composition.cli"
    root = Path(__file__).resolve().parent.parent
    import tomllib

    metadata = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert metadata["project"]["gui-scripts"]["ohmymeme"] == (
        "ohmymeme.composition.cli:main"
    )
    assert "from .composition.cli import main" in (
        root / "src/ohmymeme/__main__.py"
    ).read_text(encoding="utf-8")


def test_module_entrypoint_help_matches_bootstrap_main():
    root = Path(__file__).resolve().parent.parent
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root / "src")

    result = subprocess.run(
        [sys.executable, "-m", "ohmymeme", "--help"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--silent" in result.stdout
    assert "--debug-update" in result.stdout


def test_bootstrap_preserves_unknown_arguments(monkeypatch, tmp_path):
    from ohmymeme.composition import cli as bootstrap

    monkeypatch.setattr(bootstrap, "configure_windows_dpi", Mock())
    created = []

    class FakeApp:
        def __init__(self):
            created.append(self)

        def run(self):
            return None

    monkeypatch.setattr(bootstrap, "compose_app", lambda args: FakeApp())
    monkeypatch.setattr(bootstrap, "acquire_single_instance", lambda: True)
    monkeypatch.setattr(bootstrap, "_get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "argv", ["ohmymeme", "--unknown-benign-flag"])

    bootstrap.main()

    assert len(created) == 1


@pytest.mark.parametrize("with_stdout", (True, False))
def test_bootstrap_version_exits_before_desktop_startup(
    monkeypatch, capsys, with_stdout
):
    from ohmymeme import __version__
    from ohmymeme.composition import cli as bootstrap

    def unexpected_startup(*args):
        pytest.fail("--version entered desktop startup")

    monkeypatch.setattr(bootstrap, "acquire_single_instance", unexpected_startup)
    monkeypatch.setattr(bootstrap, "configure_windows_dpi", unexpected_startup)
    monkeypatch.setattr(bootstrap, "compose_app", unexpected_startup)
    monkeypatch.setattr(sys, "argv", ["ohmymeme", "--version"])

    with monkeypatch.context() as context:
        if not with_stdout:
            context.setattr(sys, "stdout", None)
        with pytest.raises(SystemExit) as raised:
            bootstrap.main()

    assert raised.value.code == 0
    assert capsys.readouterr().out == (f"{__version__}\n" if with_stdout else "")


def test_bootstrap_exits_when_another_instance_is_running(monkeypatch):
    # 已有实例时不创建桌面对象图，直接以 0 退出
    from ohmymeme.composition import cli as bootstrap

    composed = []
    monkeypatch.setattr(bootstrap, "configure_windows_dpi", Mock())
    monkeypatch.setattr(bootstrap, "acquire_single_instance", lambda: False)
    monkeypatch.setattr(bootstrap, "_notify_already_running", lambda: None)
    monkeypatch.setattr(bootstrap, "compose_app", lambda args: composed.append(args))
    monkeypatch.setattr(sys, "argv", ["ohmymeme"])

    with pytest.raises(SystemExit) as raised:
        bootstrap.main()

    assert raised.value.code == 0
    assert composed == []


def test_bootstrap_acquires_single_instance_before_composing(monkeypatch, tmp_path):
    # 互斥检查先于容器装配执行
    from ohmymeme.composition import cli as bootstrap

    calls = []

    class FakeApp:
        def run(self):
            calls.append("run")

    monkeypatch.setattr(bootstrap, "configure_windows_dpi", lambda: calls.append("dpi"))
    monkeypatch.setattr(
        bootstrap, "acquire_single_instance", lambda: calls.append("acquire") or True
    )
    monkeypatch.setattr(bootstrap, "compose_app", lambda args: FakeApp())
    monkeypatch.setattr(bootstrap, "_get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "argv", ["ohmymeme"])

    bootstrap.main()

    assert calls == ["dpi", "acquire", "run"]


@pytest.mark.parametrize(
    "reason",
    [
        "database requires offline migration",
        "database schema version 5 is newer than 4",
        "database schema fingerprint mismatch",
        "database application identity mismatch",
        "unknown database tables: ['other']",
        "migration_recovery_required",
    ],
)
def test_bootstrap_reports_database_schema_failure(
    monkeypatch, caplog, tmp_path, reason
):
    # 用合成异常覆盖启动失败提示及退出状态。
    from ohmymeme.adapters.sqlite.schema import UnknownDatabaseSchema
    from ohmymeme.composition import cli as bootstrap

    data_dir = tmp_path / "data directory"
    locate_data_dir = Mock(return_value=data_dir)
    monkeypatch.setattr(bootstrap, "configure_windows_dpi", Mock())
    monkeypatch.setattr(bootstrap, "_get_data_dir", locate_data_dir)
    confirm = Mock()
    monkeypatch.setattr(bootstrap, "confirm_library_upgrade", confirm)
    monkeypatch.setattr(bootstrap, "acquire_single_instance", lambda: True)
    monkeypatch.setattr(
        bootstrap, "compose_app", Mock(side_effect=UnknownDatabaseSchema(reason))
    )
    monkeypatch.setattr(sys, "argv", ["ohmymeme"])
    caplog.set_level("ERROR")

    with patch.object(bootstrap.logging.getLogger(), "addHandler"):
        with pytest.raises(SystemExit) as raised:
            bootstrap.main()

    assert raised.value.code == 1
    assert reason in caplog.text
    assert "Traceback" not in caplog.text
    locate_data_dir.assert_called_once_with()
    confirm.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [
        subprocess.TimeoutExpired(cmd="npx", timeout=600),
        subprocess.CalledProcessError(returncode=1, cmd="npx"),
    ],
)
def test_vue_autobuild_failure_only_warns(monkeypatch, error):
    # 构建超时或非零退出只告警，不阻断启动
    from ohmymeme.adapters.platform import vite_build

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(Path, "exists", lambda self: self.name == "package.json")
    monkeypatch.setattr(vite_build.subprocess, "run", Mock(side_effect=error))

    assert vite_build.ensure_vue_frontend() is None


def test_vue_autobuild_uses_source_root_and_only_missing_bundle(tmp_path, monkeypatch):
    # 迁移后的 __file__ 位于 adapters/platform，构建根仍须是项目根。
    from ohmymeme.adapters.platform import vite_build

    source = tmp_path / "src/ohmymeme/adapters/platform/vite_build.py"
    source.parent.mkdir(parents=True)
    source.touch()
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    dist = tmp_path / "src/webui/dist"
    dist.mkdir(parents=True)
    (dist / "ohmymeme.js").touch()
    run = Mock()
    monkeypatch.setattr(vite_build, "__file__", str(source))
    monkeypatch.setattr(vite_build.subprocess, "run", run)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    vite_build.ensure_vue_frontend()
    assert run.call_count == 1
    args, kwargs = run.call_args
    assert args[0][1:] == ["vite", "build"]
    assert kwargs == {"cwd": str(tmp_path), "check": False, "timeout": 600}
    (dist / "ohmymeme-desktop.js").touch()
    vite_build.ensure_vue_frontend()
    assert run.call_count == 1
    monkeypatch.setattr(sys, "frozen", True)
    vite_build.ensure_vue_frontend()
    assert run.call_count == 1


def test_single_instance_guard_is_reexported_and_failure_is_open(monkeypatch):
    # system 保留旧导入路径；机制自身异常时不阻塞启动
    from ohmymeme.adapters.platform import single_instance
    from ohmymeme.adapters.platform.system import acquire_single_instance

    assert acquire_single_instance is single_instance.acquire_single_instance

    def unavailable(name):
        raise RuntimeError("mechanism unavailable")

    monkeypatch.setattr(single_instance, "_acquire", unavailable)

    assert single_instance.acquire_single_instance() is True


def test_single_instance_lock_blocks_a_second_process():
    import uuid

    name = "OhMyMeme_Test_" + uuid.uuid4().hex
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    owner_code = (
        "from ohmymeme.adapters.platform.system import acquire_single_instance;"
        "import sys; print(acquire_single_instance(sys.argv[1]), flush=True);"
        "sys.stdin.readline()"
    )
    second_code = (
        "from ohmymeme.adapters.platform.system import acquire_single_instance;"
        "import sys; print(acquire_single_instance(sys.argv[1]))"
    )
    owner = subprocess.Popen(
        [sys.executable, "-u", "-c", owner_code, name],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env,
        text=True,
    )
    try:
        assert owner.stdout.readline().strip() == "True"
        second = subprocess.run(
            [sys.executable, "-c", second_code, name],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert second.stdout.strip() == "False", second.stderr
    finally:
        owner.stdin.write("stop\n")
        owner.stdin.flush()
        owner.wait(timeout=10)


def test_windows_auto_start_rewrites_legacy_source_command(monkeypatch):
    import types

    from ohmymeme.adapters.platform import system as platform_util

    class FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    legacy_module = "src" + ".main"
    values = {"OhMyMeme": f'"C:\\Python\\python.exe" -m {legacy_module} --silent'}
    registry = types.SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        KEY_QUERY_VALUE=1,
        KEY_SET_VALUE=2,
        REG_SZ=1,
        OpenKey=lambda *args: FakeKey(),
        QueryValueEx=lambda key, name: (values[name], 1),
        SetValueEx=lambda key, name, reserved, kind, value: values.__setitem__(
            name, value
        ),
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(platform_util.platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform_util.sys, "executable", r"C:\Python\python.exe")
    monkeypatch.setattr(platform_util.sys, "frozen", False, raising=False)

    assert platform_util.is_auto_start_enabled()
    assert values["OhMyMeme"] == '"C:\\Python\\python.exe" -m ohmymeme --silent'


def test_webui_html_exists():
    from ohmymeme.presentation.desktop.window_manager import HTML_DIR

    root = Path(__file__).resolve().parent.parent
    frontend = root / "src" / "ohmymeme" / "presentation" / "frontend"
    assert HTML_DIR.exists()
    vue_html = (HTML_DIR / "vue.html").read_text(encoding="utf-8")
    assert 'id="app-mount"' in vue_html
    assert 'src="/dist/ohmymeme-desktop.js"' in vue_html
    # 主窗口页面路由返回唯一 Vue 入口，面板由前端组件渲染。
    desktop = (
        root / "src" / "ohmymeme" / "presentation" / "desktop" / "routes" / "pages.py"
    ).read_text(encoding="utf-8")
    assert '"vue.html"' in desktop and '"vue-settings.html"' not in desktop
    assert '"index.html"' not in desktop
    assert '"settings.html"' not in desktop
    settings_vue = frontend / "settings-vue"
    assert (settings_vue / "shared" / "bridge.ts").exists()
    assert (settings_vue / "shared" / "store.ts").exists()
    shell = (settings_vue / "app" / "SettingsShell.vue").read_text(encoding="utf-8")
    assert "BaseGroup" in shell and "NetworkGroup" not in shell
    base = (settings_vue / "features" / "base" / "BaseGroup.vue").read_text(
        encoding="utf-8"
    )
    for direction in ("upload", "download"):
        for notice in ("progress", "done"):
            assert f"settings.show_{direction}_{notice}" in base
    workspace = (settings_vue / "app" / "WorkspacePanels.vue").read_text(
        encoding="utf-8"
    )
    assert "<SettingsShell" in workspace
    assert "<ExtensionManager" in workspace
    package = (root / "package.json").read_text(encoding="utf-8")
    # npm 仍可单独构建测试夹具所用的独立预览页面。
    assert '"build:settings": "vite build --config vite.settings.config.ts"' in package
    assert "build_settings.mjs" not in package


def test_vue_main_window_feature_layout_static_contract():
    root = Path(__file__).resolve().parent.parent
    frontend = root / "src" / "ohmymeme" / "presentation" / "frontend" / "main"
    vite_config = (root / "vite.config.ts").read_text(encoding="utf-8")
    vue_html = (root / "src" / "webui" / "vue.html").read_text(encoding="utf-8")
    app_shell = (frontend / "app" / "App.vue").read_text(encoding="utf-8")
    main_window = (frontend / "app" / "MainWindow.vue").read_text(encoding="utf-8")
    entry = (frontend / "app" / "main.ts").read_text(encoding="utf-8")
    bridge = frontend / "shared" / "bridge.ts"

    assert "presentation/frontend/main/app/main.ts" in vite_config
    assert "src/webui/dist" in vite_config
    assert "entryFileNames: 'ohmymeme-desktop.js'" in vite_config
    assert "inlineDynamicImports: true" in vite_config
    assert "format: 'iife'" in vite_config
    assert 'id="app-mount"' in vue_html
    assert 'src="/dist/ohmymeme-desktop.js"' in vue_html
    assert "window.focusSearch" in entry
    assert "[fixedCollections, customCollections]" in main_window
    assert "[-2, -3, -4].flatMap" in main_window
    assert "<MainWindow />" in app_shell
    assert "await loadInitData()" in main_window
    assert main_window.index("api('rescan_cache')") < main_window.index(
        "api('run_auto_sync')"
    )
    assert "setTimeout(runBackground, 300)" in main_window
    assert "pointercancel" in main_window
    assert "reorder_collection_members" in (
        frontend / "features" / "memes" / "useMemes.ts"
    ).read_text(encoding="utf-8")
    assert "start_native_drag" in (
        frontend / "features" / "memes" / "useMemes.ts"
    ).read_text(encoding="utf-8")

    raw_bridge_users = [
        path
        for path in frontend.parent.rglob("*.*")
        if path.suffix in {".ts", ".vue"}
        and (
            "pywebview.api" in path.read_text(encoding="utf-8")
            or "window.pywebview" in path.read_text(encoding="utf-8")
            or ".pywebview?.api" in path.read_text(encoding="utf-8")
        )
    ]
    assert raw_bridge_users == [frontend.parent / "shared" / "bridge" / "client.ts"]


def test_sorting_visual_feedback_static_contract():
    # 现用主窗口前端为 Vue：排序/框选语义读取 MainWindow.vue/useMemes.ts/useDragSort.ts/gridInteraction.ts/style.css
    root = Path(__file__).resolve().parent.parent
    main = root / "src" / "ohmymeme" / "presentation" / "frontend" / "main"
    style_css = (main / "app" / "style.css").read_text(encoding="utf-8")
    main_window = (main / "app" / "MainWindow.vue").read_text(encoding="utf-8")
    main_ts = (main / "app" / "main.ts").read_text(encoding="utf-8")
    use_memes = (main / "features" / "memes" / "useMemes.ts").read_text(
        encoding="utf-8"
    )
    use_drag = (main / "features" / "sorting" / "useDragSort.ts").read_text(
        encoding="utf-8"
    )
    grid_interaction = (main / "features" / "sorting" / "gridInteraction.ts").read_text(
        encoding="utf-8"
    )

    def rule(selector):
        match = re.search(
            re.escape(selector) + r"\s*\{(?:(?!\}).)*?\}", style_css, re.DOTALL
        )
        assert match, f"sorting styles must remain locally inspectable: {selector}"
        return match.group(0)

    # 初始全视图：分组为空且 activeCollection 为 null
    assert re.search(r"\bcollections:\s*\[\]", use_memes)
    assert re.search(r"\bactiveCollection:\s*null\b", use_memes)

    # 网格容器：唯一滚动容器 + 关闭浏览器滚动锚定（virtua 前置要求）
    grid_wrap = rule("#grid-wrap")
    assert re.search(r"overflow-y\s*:\s*auto", grid_wrap)
    assert re.search(r"padding\s*:\s*10px", grid_wrap)
    assert re.search(r"overflow-anchor\s*:\s*none", grid_wrap)

    # folder 网格不虚拟化：保留最小卡宽 112px 与 10px 间隙契约
    folder_grid = rule(".meme-grid")
    assert re.search(
        r"grid-template-columns\s*:\s*repeat\(auto-fill, minmax\(112px, 1fr\)\)",
        folder_grid,
    )
    assert re.search(r"gap\s*:\s*10px", folder_grid)

    # 外层网格容器改为 block（真实排版在虚拟行内），保留几何 gap 供拖拽引擎读取
    outer_grid = rule("#meme-grid")
    assert re.search(r"display\s*:\s*block", outer_grid)
    assert re.search(r"column-gap\s*:\s*10px", outer_grid)
    assert re.search(r"row-gap\s*:\s*10px", outer_grid)

    # 虚拟行：按脚本列数切分并保留 10px 列间隙
    virtual_row = rule(".virtual-meme-row")
    assert re.search(
        r"grid-template-columns\s*:\s*repeat\(var\(--meme-cols\), minmax\(0, 1fr\)\)",
        virtual_row,
    )
    assert re.search(r"column-gap\s*:\s*10px", virtual_row)

    # 整理模式沿用普通卡片的边框宽度。
    sorting_rule = rule("#meme-grid.sort-enabled .meme-card")
    assert re.search(r"transform\s*:\s*scale\(0\.95\)", sorting_rule)
    assert "outline" not in sorting_rule
    assert re.search(r"border\s*:\s*2px\s+solid", rule(".meme-card"))
    organize_rule = rule("#meme-grid.select-enabled .meme-card:not(.skeleton)")
    assert not re.search(r"border(?:-width)?\s*:", organize_rule)

    # 稳定卡晃动：排除拖拽/FLIP/入场态，用独立 rotate 属性（不得用 transform）
    shake_selector = (
        "#meme-grid.sort-enabled:not(.drag-active) "
        ".meme-card:not(.dragging):not(.sort-enter)"
    )
    shake_rule = rule(shake_selector)
    assert re.search(r"animation\s*:\s*sort-shake\s+", shake_rule)
    assert "transform" not in shake_rule, (
        "sorting shake must use the independent rotate property so it cannot replace "
        "drag or FLIP transforms"
    )
    shake_keyframes = re.search(
        r"@keyframes\s+sort-shake\s*\{(?P<body>.*?)\n\}",
        style_css,
        re.DOTALL,
    )
    assert shake_keyframes, "sorting shake must define named keyframes"
    assert re.search(r"rotate\s*:\s*-0\.75deg", shake_keyframes.group("body"))
    assert re.search(r"rotate\s*:\s*0\.75deg", shake_keyframes.group("body"))

    # reduced-motion 尊重
    reduce_blocks = re.findall(
        r"@media\s*\(prefers-reduced-motion\s*:\s*reduce\)\s*\{(.*?)\n\}",
        style_css, re.DOTALL,
    )
    reduced_shake = next(body for body in reduce_blocks if shake_selector in body)
    assert re.search(r"animation\s*:\s*none", reduced_shake)
    assert re.search(r"rotate\s*:\s*0deg", reduced_shake)

    # 拖拽中取消过渡
    dragging = rule("#meme-grid.sort-enabled .meme-card.dragging")
    assert re.search(r"transition\s*:\s*none", dragging)

    # 网格位移只有按 ID 匹配的 FLIP，行容器不保留退场的旧卡片。
    assert "<TransitionGroup" not in main_window
    assert "card.animate([" in main_window
    assert "cubic-bezier(0.2, 0, 0, 1)" in main_window

    # 拖动预览与整理卡片同尺寸，抓取点按同一缩放比例计算。
    assert "GHOST_SCALE = 0.95" in use_drag
    assert "scale(${drag.ghost.scale})" in main_window

    # 全局槽位与原点数学在纯 helper：不读 DOM、不做 DOM 卡数 clamp
    assert "slotOrigin" in grid_interaction
    assert "captureVisibleCards()" in main_window
    assert "GRID_MOVE_EASING" in main_window
    assert "getBoundingClientRect" not in grid_interaction
    assert "querySelectorAll" not in grid_interaction

    # 网格几何：由 MainWindow 采集未变换布局尺寸与客户区（scale 不进入槽位数学）
    assert "offsetWidth" in main_window
    assert "offsetHeight" in main_window, (
        "grid slot geometry must use untransformed layout dimensions so sorting scale "
        "cannot shift drag insertion slots"
    )
    assert re.search(r"getComputedStyle\(\s*wrap\s*\)", main_window)
    assert re.search(r"getComputedStyle\(\s*grid\s*\)", main_window)
    assert re.search(r"wrap\.clientWidth", main_window)
    assert re.search(r"startMargin\.value\s*-\s*wrap\.scrollTop", main_window)

    grid_slot = re.search(
        r"export function gridSlotIndex\([^)]*\)[^{]*\{(?P<body>.*?)\n\}",
        grid_interaction,
        re.DOTALL,
    )
    assert grid_slot, "grid slot index must remain locally inspectable"
    grid_slot_body = grid_slot.group("body")
    assert re.search(r"clientX\s*-\s*originX", grid_slot_body)
    assert re.search(r"clientY\s*-\s*originY", grid_slot_body)
    assert re.search(r"row\s*\*\s*cols\s*\+\s*col", grid_slot_body)
    assert "return null" in grid_slot_body
    assert "querySelectorAll" not in grid_slot_body

    # 持久化：分组内走 reorder_collection_members；全部/未分类走 reorder_memes
    assert re.search(r"reorder_collection_members", use_memes)
    assert re.search(r"reorder_memes", use_memes)
    assert re.search(
        r"state\.activeCollection\s*&&\s*state\.activeCollection\s*>\s*0",
        use_memes,
    )
    assert re.search(r"persistFn\(ids\)", use_drag)
    # 提交取自扩展后的完整连续窗口，且保存期间冻结事件与分页（不可变副本）
    assert re.search(r"getWindow\(\)\.items\.map", use_drag)
    assert "freezeForPersist" in use_drag
    assert "invalidateRequests" in use_drag
    assert "dragState.saving" in use_drag

    # 排序资格：搜索/标签禁用；全部/未分类/正 ID 可排
    assert re.search(r"q\s*\|\|\s*state\.activeTags\.size\s*>\s*0", use_memes)
    assert re.search(
        r"state\.activeCollection\s*===\s*null\s*\|\|\s*"
        r"state\.activeCollection\s*===\s*-4\s*\|\|\s*"
        r"state\.activeCollection\s*>\s*0",
        use_memes,
    )

    # MainWindow 绑定：sort-enabled 仅在可排序时启用；整理模式点选/拖拽/框选合并；复制被整理模式守卫
    assert re.search(
        r"'sort-enabled':\s*sortEnabled\s*&&\s*canReorder\(\)", main_window
    )
    assert re.search(r"'select-enabled':\s*sortEnabled", main_window)
    # folder 头块先于虚拟列表起点，且不包含 Virtualizer；依赖库已彻底移除
    virtualizer_tag = re.search(r"<Virtualizer(?![A-Za-z])", main_window)
    assert virtualizer_tag, "virtual list tag must remain locally inspectable"
    assert 'class="meme-card folder-card"' in main_window[: virtualizer_tag.start()]
    assert main_window.index('class="meme-grid folder-grid"') < virtualizer_tag.start()
    assert "drag-select" not in main_window
    assert "drag-select" not in main_ts
    toggle_sort = re.search(
        r"function toggleSort\(\)\s*\{(?P<body>.*?)\n\}", main_window, re.DOTALL
    )
    assert toggle_sort, "toolbar sort toggle must remain locally inspectable"
    assert re.search(
        r"if\s*\(sortEnabled\.value\)\s*drag\.enable\(\)", toggle_sort.group("body")
    )
    assert re.search(r"if\s*\(sortEnabled\.value\)\s*return", main_window)
    assert "function onCardClick(meme: Meme, pointer = true)" in main_window
    assert re.search(r"function toggleSelected\(id: number\)", main_window)
    # ESC 优先级：右键菜单 → 活动框选/排序手势（第一次不退出整理）→ 退出整理 → 隐藏窗口
    esc = re.search(
        r"function onDocKeydown\(e: KeyboardEvent\)\s*\{(?P<body>.*?)\n\}",
        main_window,
        re.DOTALL,
    )
    assert esc, "ESC ordering must remain locally inspectable"
    body = esc.group("body")
    escape_guard = "if (e.key !== 'Escape' || e.repeat) return"
    assert body.index("if (modalOpen || activePanel.value ||") < body.index(escape_guard)
    esc_body = body.split(escape_guard, 1)[1]
    assert esc_body.index("marqueeSession") < esc_body.index("sortEnabled.value")
    assert esc_body.index("drag.dragState.active") < esc_body.index("sortEnabled.value")


def test_virtual_meme_grid_static_contract():
    root = Path(__file__).resolve().parent.parent
    main = root / "src" / "ohmymeme" / "presentation" / "frontend" / "main"
    main_window = (main / "app" / "MainWindow.vue").read_text(encoding="utf-8")
    style_css = (main / "app" / "style.css").read_text(encoding="utf-8")
    use_memes = (main / "features" / "memes" / "useMemes.ts").read_text(
        encoding="utf-8"
    )

    # 行级 Virtualizer：virtua/vue + 外部滚动容器 + 固定行距/缓冲/不 shift
    assert "from 'virtua/vue'" in main_window
    virtualizer = main_window[
        main_window.index("<Virtualizer") : main_window.index("</Virtualizer>")
    ]
    assert ':data="rows"' in virtualizer
    assert ':scroll-ref="gridWrapRef' in virtualizer
    assert ':start-margin="startMargin"' in virtualizer
    assert ':item-size="measuredRowPitch"' in virtualizer
    assert ':buffer-size="200"' in virtualizer
    assert ':shift="false"' in virtualizer
    assert ':item-props="rowItemProps"' in virtualizer

    # 每行在查询内绑定全局起点，换序和分页不会重挂整行。
    assert ':key="state.queryGen + \':\' + row.start"' in virtualizer
    assert 'class="virtual-meme-row"' in virtualizer
    assert ':data-row-start="row.start"' in virtualizer

    # 未加载槽位生成同尺寸静态骨架：行内 template v-for 按「真卡 Meme.id / 骨架槽位」分键，无 img/事件/真实 id
    assert re.search(
        r'<template v-for="entry in rowSlots\(row\)" :key="entry\.meme \? \'m\' \+ entry\.meme\.id : \'s\' \+ entry\.index">',
        virtualizer,
    )
    # 真卡直接作为虚拟行 grid 子项（不再包依赖库 option），保留槽位/模型 id 与整理模式 aria
    assert re.search(r'<div\s+v-if="entry\.meme"\s+class="meme-card"', virtualizer)
    assert ':data-slot-index="entry.index"' in virtualizer
    assert ':data-meme-id="entry.meme.id"' in virtualizer
    assert (
        ':aria-pressed="sortEnabled ? state.selectedIds.has(entry.meme.id) : undefined"'
        in virtualizer
    )
    assert (
        '<div v-else class="meme-card skeleton" aria-hidden="true"></div>'
        in virtualizer
    )
    assert re.search(r"\.meme-card\.skeleton\s*\{", style_css)

    # 真卡保留原事件/图片/名称/徽标
    for token in (
        "onCardClick",
        "onMemeRightClick",
        "onCardPointerDown",
        "onCardMouseEnter",
        "memeSrc",
        "gif-badge",
        "meme-name",
    ):
        assert token in virtualizer
    assert "drag-select" not in virtualizer
    # 仅为 registry 重挂保存的 cache 与 selectionEpoch 已随依赖库移除
    assert ":cache=" not in virtualizer
    assert "selectionEpoch" not in main_window

    # 面包屑右侧播报数量及加载状态，失败时提供可操作的重试按钮。
    assert 'class="grid-foot grid-status" aria-live="polite"' in main_window
    assert "共 {{ state.total }} 项" in main_window
    assert "加载中…" in main_window
    assert "加载失败" in main_window
    assert 'role="status" aria-atomic="true"' in main_window
    footer_start = main_window.index('class="grid-foot grid-status" aria-live="polite"')
    footer = main_window[footer_start : main_window.index("</div>", footer_start)]
    # 加载分支优先，错误分支互斥且为精确文案的实际按钮（不是整块可点击 div）
    assert re.search(
        r'<template v-if="state\.loading \|\| state\.rangeLoading">加载中…</template>',
        footer,
    )
    assert '<NButton v-else-if="state.loadError"' in footer
    assert "加载失败，点击重试" in footer
    assert 'aria-label="重新加载表情包"' in footer
    assert '@click="retryFailedRange"' in footer
    assert ':disabled="retryDisabled"' in footer
    # handler 只重放当前失败目标（分页/首屏/初始化/计数），由本地单飞与票号门禁包裹
    retry_handler = re.search(
        r"async function retryFailedRange\(\)\s*\{(?P<body>.*?)\n\}",
        main_window,
        re.DOTALL,
    )
    assert retry_handler, "footer retry handler must remain locally inspectable"
    retry_body = retry_handler.group("body")
    assert "await retryRange()" in retry_body
    assert "retryDisabled.value" in retry_body
    assert "retryPending" in retry_body
    assert "retryTicket" in retry_body
    assert "windowUnmounted" in retry_body
    assert re.search(
        r"const retryDisabled = computed\(\(\) => retryPending\.value "
        r"\|\| gridActionBusy\.value \|\| state\.loading \|\| state\.rangeLoading\)",
        main_window,
    )

    # 旧顺序加载驱动彻底移除，两套加载逻辑不得并存
    for removed in (
        "loadMore",
        "spacerHeight",
        "measureGrid",
        "ensureFilled",
        "onGridScroll",
        "gridFootRef",
        "hasMore",
        "loadingMore",
    ):
        assert removed not in main_window
        assert removed not in use_memes
    assert "grid-spacer" not in main_window
    assert ".grid-spacer" not in style_css

    # 连续区间模型与查询/窗口代次接线
    assert re.search(r"lo:\s*0", use_memes)
    assert re.search(r"hi:\s*0", use_memes)
    assert "slots:" in use_memes
    assert "queryGen:" in use_memes
    assert "rangeGen:" in use_memes
    for token in ("ensureRange", "setLoadedSlice", "pinLoadedRange", "loadedSlice"):
        assert token in use_memes
    assert "loadedSlice()" in main_window
    assert "setLoadedSlice(" in main_window
    assert "ensureRange(" in main_window
    assert "pinLoadedRange()" in main_window
    assert "pinLoadedRange({ allowExtension: true })" in main_window
    assert "invalidateRangeRequests" in main_window
    assert "state.queryGen" in main_window
    assert "browseKey" in main_window
    # 拖拽失效判据不依赖普通补页推进的 rangeGen：扩展 pin 生命周期只由查询/布局/浏览键/总数约束
    assert "state.rangeGen" not in main_window


def test_virtual_grid_experience_static_contract():
    # S4 体验收尾静态契约：footer 重试与回顶按钮的接线、位置与样式；
    # 只读源码断言，不执行前端，也不声称证明不同 DPI 下的实际排版结果
    root = Path(__file__).resolve().parent.parent
    main = root / "src" / "ohmymeme" / "presentation" / "frontend" / "main"
    main_window = (main / "app" / "MainWindow.vue").read_text(encoding="utf-8")
    style_css = (main / "app" / "style.css").read_text(encoding="utf-8")

    def block(pattern):
        match = re.search(pattern, main_window, re.DOTALL)
        assert match, f"S4 experience block must remain locally inspectable: {pattern}"
        return match.group("body")

    def rule(selector):
        match = re.search(
            re.escape(selector) + r"\s*\{(?:(?!\}).)*?\}", style_css, re.DOTALL
        )
        assert match, f"experience styles must remain locally inspectable: {selector}"
        return match.group(0)

    # 显隐只读滚动容器：0 视口不显示，超过两屏（恰两屏不显示）才显示
    sync_body = block(r"function syncBackToTopVisibility\(\)\s*\{(?P<body>.*?)\n\}")
    assert re.search(r"wrap\.clientHeight\s*>\s*0", sync_body)
    assert re.search(r"wrap\.scrollTop\s*>\s*2\s*\*\s*wrap\.clientHeight", sync_body)
    assert "showBackToTop" in sync_body

    # 回顶：卸载/手势/虚拟化门禁、wrap 判空、优先 handle.scrollTo(0) 且异常回退、
    # 焦点归宿、普通 requestVisibleRange 收尾（不 search、不重试、不新建定时器）
    back_body = block(r"function backToTop\(\)\s*\{(?P<body>.*?)\n\}")
    assert "windowUnmounted" in back_body
    assert "gridActionBusy" in back_body
    assert "virtualReady" in back_body
    assert re.search(r"if\s*\(!wrap\s*\|\|\s*!wrap\.isConnected\)\s*return", back_body)
    assert "handle.scrollTo(0)" in back_body
    assert "wrap.scrollTop = 0" in back_body
    assert "restoreFocusFromRemovedButton" in back_body
    assert "requestVisibleRange()" in back_body
    assert "requestVisibleRangeNow" not in back_body
    assert "search(" not in back_body
    assert "retryRange" not in back_body
    assert "setTimeout" not in back_body
    focus_body = block(
        r"function restoreFocusFromRemovedButton\([^)]*\)\s*\{(?P<body>.*?)\n\}"
    )
    assert re.search(
        r"gridWrapRef\.value\?\.focus\(\{\s*preventScroll:\s*true\s*\}\)", focus_body
    )
    # 结算时复核焦点归属：仅当焦点确实随按钮丢失（未被用户移走）才交还网格
    assert "document.activeElement" in focus_body
    assert "document.body" in focus_body
    assert 'tabindex="-1"' in main_window

    # 初始化成功后按当前视口刷新，失败时保留初始化重试入口。
    assert re.search(r"if \(initOk\)\s*\{[^{}]*await refreshViewport\(\)\s*\}", main_window)
    # 总数和重试在常驻面包屑右侧，回顶按钮仍在滚动容器外。
    assert 'class="grid-foot grid-status" aria-live="polite"' in main_window
    assert main_window.index('id="breadcrumb"') < main_window.index('class="grid-foot grid-status"')
    back_index = main_window.index('id="back-to-top"')
    assert main_window.index('id="grid-wrap"') < main_window.index('id="organize-bar"') < back_index
    button = main_window[
        main_window.rindex("<NButton", 0, back_index) : main_window.index(
            "</NButton>", back_index
        )
    ]
    assert "virtualReady" in button
    assert "state.total > 0" in button
    assert "showBackToTop" in button
    assert "with-organize-bar" in button
    assert ':disabled="gridActionBusy"' in button
    assert 'title="回到顶部"' in button
    assert 'aria-label="回到顶部"' in button
    assert '@click="backToTop"' in button
    assert "<ArrowUp" in button
    assert re.match(
        r"</NButton>\s*</div>\s*</div>",
        main_window[main_window.index("</NButton>", back_index) :],
    )

    # 回顶按钮位于工具栏右侧，居中工具栏在正常布局中预留高度。
    back_rule = rule("#back-to-top")
    assert re.search(r"position\s*:\s*absolute", back_rule)
    assert re.search(r"right\s*:\s*14px", back_rule)
    assert re.search(r"bottom\s*:\s*14px", back_rule)
    assert re.search(r"z-index\s*:\s*20", back_rule)
    organize_rule = rule("#back-to-top.with-organize-bar")
    assert re.search(r"bottom\s*:\s*16px", organize_rule)
    assert re.search(r"\.grid-retry\s*\{", style_css)
    main_rule = rule("#main")
    assert re.search(r"position\s*:\s*relative", main_rule)
    bar_rule = rule("#organize-bar")
    assert re.search(r"position\s*:\s*relative", bar_rule)
    assert re.search(r"align-self\s*:\s*center", bar_rule)
    assert re.search(r"flex\s*:\s*0 0 auto", bar_rule)


def test_main_window_typecheck_scope_static_contract():
    # tsconfig 是带注释的 JSONC：不做整文件 json.loads，改按 include/exclude 局部块精确核对。
    # 该合同只核对配置文本集合，不等同于运行 vue-tsc 的结论。
    root = Path(__file__).resolve().parent.parent
    tsconfig = (root / "tsconfig.json").read_text(encoding="utf-8")

    assert '"strict": true' in tsconfig
    for flag in (
        "noUncheckedIndexedAccess",
        "exactOptionalPropertyTypes",
        "noFallthroughCasesInSwitch",
        "noPropertyAccessFromIndexSignature",
        "forceConsistentCasingInFileNames",
        "verbatimModuleSyntax",
    ):
        assert f'"{flag}": true' in tsconfig

    include_match = re.search(r'"include"\s*:\s*\[(?P<body>.*?)\]', tsconfig, re.DOTALL)
    exclude_match = re.search(r'"exclude"\s*:\s*\[(?P<body>.*?)\]', tsconfig, re.DOTALL)
    assert (
        include_match and exclude_match
    ), "tsconfig include/exclude must remain locally inspectable"
    include_items = re.findall(r'"([^"]+)"', include_match.group("body"))
    exclude_items = re.findall(r'"([^"]+)"', exclude_match.group("body"))
    assert include_items == [
        "src/ohmymeme/presentation/frontend/main/app/**/*.vue",
        "src/ohmymeme/presentation/frontend/main/app/**/*.ts",
        "src/ohmymeme/presentation/frontend/main/features/**/*.ts",
        "src/ohmymeme/presentation/frontend/main/features/**/*.vue",
        "src/ohmymeme/presentation/frontend/main/shared/**/*.ts",
        "src/ohmymeme/presentation/frontend/settings-vue/**/*.ts",
        "src/ohmymeme/presentation/frontend/settings-vue/**/*.vue",
        "tests/frontend/**/*.ts",
    ]
    assert exclude_items == [
        "node_modules",
        "src/ohmymeme/presentation/frontend/main/shared/bridge.ts",
        "src/ohmymeme/presentation/frontend/main/app/main.ts",
    ]
    # 接线测试临时排除已删除；bridge.ts/main.ts 仅作根文件排除（被 import 时仍进依赖图）
    assert "main_window_virtual" not in tsconfig
    assert "被纳管调用方 import 时仍进入依赖检查" in tsconfig
    assert "pywebview 注入入口暂不作为根文件" in tsconfig


def test_visible_marquee_static_contract():
    # 自研可见区框选：无依赖库 import/注册/option metrics/registry 残留；
    # 空白入口、overlay、快照 XOR、取消路径与键盘替代可静态检查（不在 Python 里模拟浏览器布局）
    root = Path(__file__).resolve().parent.parent
    main = root / "src" / "ohmymeme" / "presentation" / "frontend" / "main"
    main_window = (main / "app" / "MainWindow.vue").read_text(encoding="utf-8")
    main_ts = (main / "app" / "main.ts").read_text(encoding="utf-8")
    style_css = (main / "app" / "style.css").read_text(encoding="utf-8")
    grid_interaction = (main / "features" / "sorting" / "gridInteraction.ts").read_text(
        encoding="utf-8"
    )

    # 依赖库彻底移除：无 import、无注册、无 option metrics / registry 残留
    assert "vue-drag-select" not in main_ts
    assert "VueDragSelect" not in main_ts
    assert "drag-select" not in main_ts
    for removed in (
        "dragSelectRef",
        "drag-select-option",
        "installOptionMetrics",
        "optionMetricsInstalled",
        "selectionEpoch",
        "mountedRealCardFingerprint",
        "maybeResetSelectionRegistry",
        "flushPendingWork",
        "onBoxSelection",
        "boxSelecting",
        "dragSelectDisabled",
        "virtualCache",
        "SCROLL_END_CLEANUP_DELAY",
    ):
        assert removed not in main_window
    assert ".drag-select-option" not in style_css

    # 框选数学由纯 helper 提供，MainWindow 只组合（不扫描 slots 全库、不用 index 造选项）
    for helper in ("normalizeMarqueeRect", "rectIntersects", "applyMarqueeSelection"):
        assert helper in grid_interaction
    assert "normalizeMarqueeRect(" in main_window
    assert "rectIntersects(" in main_window
    assert "applyMarqueeSelection(" in main_window

    # 空白起手入口与会话处理
    assert '@pointerdown="onGridBlankPointerDown"' in main_window
    assert "function onGridBlankPointerDown(" in main_window
    assert "function onMarqueePointerMove(" in main_window
    assert "function onMarqueePointerUp(" in main_window
    assert "MARQUEE_THRESHOLD = 8" in main_window

    # overlay：独立固定层、不接收指针、无 tabindex、aria-hidden
    overlay = re.search(r"\.marquee-overlay\s*\{(?:(?!\}).)*?\}", style_css, re.DOTALL)
    assert overlay, "marquee overlay styles must remain locally inspectable"
    overlay_body = overlay.group(0)
    assert re.search(r"position\s*:\s*fixed", overlay_body)
    assert re.search(r"pointer-events\s*:\s*none", overlay_body)
    assert re.search(r"z-index\s*:\s*15", overlay_body)
    assert re.search(r"background\s*:\s*var\(--blue-a3\)", overlay_body)
    assert 'class="marquee-overlay"' in main_window
    assert 'aria-hidden="true"' in main_window

    # 快照 XOR / 单帧命中 / 骨架排除 / 取消回滚
    assert "baseSelected" in main_window
    assert "marqueeSessionValid(" in main_window
    assert "scheduleMarqueeFrame(" in main_window
    assert "cancelMarquee(" in main_window
    assert "pointHitsSkeleton(" in main_window
    # 工具栏统一忙碌态：活动框选/排序期间禁用全选/取消选择/批量删除
    assert "interactionBusy" in main_window
    # 滚动取消与手势仲裁（卡片起手不画框、框选不抢卡片 click）
    assert re.search(
        r"if\s*\(marqueeSession\)\s*cancelMarquee\('scroll'\)", main_window
    )
    assert re.search(r"if\s*\(marqueeSession\)\s*return", main_window)
    # 键盘替代：Enter/Space 勾选与工具栏按钮保持
    assert "function toggleSelected(id: number)" in main_window
    assert "全选" in main_window
    assert "batchDelete" in main_window


def test_drag_autoscroll_static_contract():
    # 拖拽引擎静态契约：单 rAF pump、稳定容器捕获、全局槽位/挂载真卡门禁、
    # 扩展 pin、整段提交与 saving 隔离；验证路径接线，不声称静态断言证明滚动体验
    root = Path(__file__).resolve().parent.parent
    main = root / "src" / "ohmymeme" / "presentation" / "frontend" / "main"
    main_window = (main / "app" / "MainWindow.vue").read_text(encoding="utf-8")
    style_css = (main / "app" / "style.css").read_text(encoding="utf-8")
    use_drag = (main / "features" / "sorting" / "useDragSort.ts").read_text(
        encoding="utf-8"
    )
    grid_interaction = (main / "features" / "sorting" / "gridInteraction.ts").read_text(
        encoding="utf-8"
    )

    # 单 rAF pump：自排队、结束/取消取消帧、dt clamp 32ms
    assert "function frameStep(" in use_drag
    assert "requestAnimationFrame(next => frameStep(s, next))" in use_drag
    assert "cancelAnimationFrame(" in use_drag
    assert "FRAME_MS = 32" in use_drag
    assert re.search(r"Math\.min\(FRAME_MS", use_drag)
    # 速度曲线与阈值来自纯 helper（64px 触发区、±800px/s 二次曲线，上下对称）
    assert "edgeScrollVelocity(" in use_drag
    assert "export function edgeScrollVelocity(" in grid_interaction
    assert re.search(r"EDGE_ZONE_MAX\s*=\s*64", grid_interaction)
    assert re.search(r"EDGE_SPEED_MAX\s*=\s*800", grid_interaction)

    # 稳定容器捕获 + 全局槽位/挂载真卡门禁 + 单飞扩页
    assert "setPointerCapture(" in use_drag
    assert "getScrollFrame" in use_drag
    assert re.search(r"getTarget:\s*getDragTarget", main_window)
    assert "data-slot-index" in main_window
    assert "gridSlotIndex(" in main_window
    assert "loadedScrollFrontier(" in main_window
    assert "function ensureDragRange(" in main_window

    # 双 pin：扩展许可 + 保存冻结；在途请求失效；saving 门禁拒绝新手势
    assert "acquireExtensionPin" in use_drag
    assert "freezeForPersist" in use_drag
    assert "invalidateRequests" in use_drag
    assert re.search(
        r"if\s*\(dragState\.saving \|\| session\)\s*return false", use_drag
    )
    assert "pinLoadedRange({ allowExtension: true })" in main_window
    assert "invalidateRangeRequests" in main_window

    # 结算副作用按原会话上下文门控；丢捕获取消；手势结束补发视口请求；图片禁用原生 HTML5 拖拽
    assert "contextLive" in use_drag
    assert "onGridLostPointerCapture" in main_window
    assert "restoreViewportBudget" in main_window
    assert 'draggable="false"' in main_window
    assert "pointerSlotLoadedAfter" in main_window

    # 独立固定预览与等尺寸占位，源卡内容只在预览中绘制。
    ghost = re.search(r"\.drag-ghost\s*\{(?:(?!\}).)*?\}", style_css, re.DOTALL)
    assert ghost, "drag ghost styles must remain locally inspectable"
    assert re.search(r"position\s*:\s*fixed", ghost.group(0))
    assert re.search(r"pointer-events\s*:\s*none", ghost.group(0))
    assert "drag-placeholder" in style_css and "drag-placeholder" in main_window
    assert re.search(r"\.meme-card\.drag-placeholder > \*\s*\{\s*visibility: hidden", style_css)
    assert re.search(r"prefers-reduced-motion\s*:\s*reduce", style_css)

    # S2 临时适配彻底移除（无 live-card / deltaY / 可见段剪裁 / 保存标志残留）
    for removed in (
        "deltaY",
        "liveCard",
        "createLiveCard",
        "collectMountedSegment",
        "insideVisibleSegment",
        "normalizePointerEvent",
        "visibleDragSession",
        "persistInFlight",
    ):
        assert removed not in use_drag
        assert removed not in main_window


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
    from ohmymeme.presentation.desktop.security import (
        safe_serve_filename as _safe_serve_filename,
    )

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
    from ohmymeme.presentation.desktop.security import host_allowed as _host_allowed

    assert _host_allowed("127.0.0.1", 12345)
    assert _host_allowed("127.0.0.1:12345", 12345)
    assert _host_allowed("localhost:12345", 12345)
    assert not _host_allowed("evil.example.com", 12345)
    assert not _host_allowed("evil.example.com:12345", 12345)
    assert not _host_allowed("127.0.0.1:9999", 12345)
    assert not _host_allowed("", 12345)


def test_storage_dir_validation(tmp_path):
    from ohmymeme.presentation.desktop.api.shared import _storage_dir_validation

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


def test_storage_move_save_failure_rolls_back_files_and_config(tmp_path):
    from ohmymeme.composition.container import Container

    data_dir = tmp_path / "data"
    with patch("ohmymeme.adapters.config_store._get_data_dir", return_value=data_dir):
        cfg = Config(tmp_path / "config.json")
        old = cfg.cache_dir
        source = old / "nested" / "meme.png"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"meme")
        destination = tmp_path / "destination"
        container = Container(tmp_path / "container")
        api = container.create_webui()._settings_api
        api._cfg = cfg

        with patch(
            "ohmymeme.adapters.config_store.Config.save",
            side_effect=OSError("disk full"),
        ):
            result = api.apply_storage_dir(str(destination), move_files=True)

    assert result["ok"] is False
    assert source.read_bytes() == b"meme"
    assert not (destination / "nested" / "meme.png").exists()
    assert cfg.get("cache_dir") == ""
