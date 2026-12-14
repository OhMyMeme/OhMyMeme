import ast
import io
import json
import sys
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT.parents[1] / "packages/plugin-sdk/src"))

import ohmymeme_plugin_qqnt as qq  # noqa: E402
from ohmymeme_plugin_sdk import (  # noqa: E402
    PluginContext,
    Registrar,
    TaskCancelled,
    ValidationError,
    load_descriptor,
)
from ohmymeme_plugin_sdk.worker import WorkerContext  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_defaults(tmp_path, monkeypatch):
    # 空配置也只访问本次测试目录。
    resolve = qq._default_paths
    monkeypatch.setattr(
        qq, "_default_paths",
        lambda: (tmp_path / "Tencent Files", tmp_path / "UserDataInfo.ini"),
    )
    return resolve


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    # 任何非显式假响应都禁止联网。
    monkeypatch.setattr(
        qq.urllib.request, "urlopen",
        Mock(side_effect=AssertionError("real network prohibited")),
    )


class Context(PluginContext):
    # 只实现协议服务，既不导入宿主也不提交真实图库。
    def __init__(self, root, settings=None, uses=None):
        self.workspace = root / "workspace"
        self.workspace.mkdir(exist_ok=True)
        self.settings = dict(settings or {})
        self.grants = {}
        for key in ("ini_path", "userdata_path"):
            if self.settings.get(key) and Path(self.settings[key]).is_absolute():
                token = "fixture-" + key
                self.grants[token] = (self.settings[key], "read")
                self.settings[key] = token
        self.paths, self.calls, self.events, self.kv = [], [], [], {}
        self.cancel = False
        self.import_result = {"imported_ids": [101], "rejected": 2}
        super().__init__(
            "qqnt-fixture", self.dispatch,
            report=self.events.append, cancelled=lambda: self.cancel,
            uses=uses or ["library.import@1", "dialog@1", "config@1", "storage@1", "resource@1"],
        )

    # KV、路径和导入结果均为内存桩。
    def dispatch(self, service, method, arguments, timeout=None):
        self.calls.append((service, method, arguments))
        if service == "storage@1":
            if method == "get":
                return {"value": self.kv.get(arguments["key"])}
            self.kv[arguments["key"]] = arguments["value"]
            return {"ok": True}
        if service == "config@1":
            self.settings.update(arguments["patch"])
            return self.settings
        if service == "dialog@1":
            if not self.paths:
                return {"grants": []}
            token = "selected-" + str(len(self.grants))
            self.grants[token] = (self.paths[0], arguments["mode"])
            return {"grants": [{"grant_id": token, "display_path": self.paths[0]}]}
        if service == "resource@1":
            path, mode = self.grants[arguments["grant_id"]]
            assert method == "path.resolve" and mode == arguments["mode"]
            return {"path": path}
        for item in arguments["items"]:
            assert not Path(item["path"]).is_absolute()
            assert (self.workspace / item["path"]).is_file()
        return self.import_result


# 假目录覆盖有效、损坏、未知数据，校验责任留在图库服务。
def source(tmp_path):
    root = tmp_path / "userdata"
    path = Path(qq.get_emoji_dir(root, "10001"))
    path.mkdir(parents=True)
    (path / "valid").write_bytes(b"\x89PNG\r\n\x1a\n" + b"fake-png")
    (path / "corrupt.png").write_bytes(b"not-image")
    (path / "oversize.png").write_bytes(b"large-image-fixture")
    return root, path


def test_descriptor_registration_and_closed_arguments(tmp_path):
    descriptor = load_descriptor(ROOT)
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    qq.create_plugin().register(registrar)
    registrar.freeze()
    ctx = Context(tmp_path)
    with pytest.raises(ValidationError):
        registrar.dispatch(
            "import", ctx, {"qq_number": "10001", "output_dir": "host-cache"}
        )
    with pytest.raises(ValidationError):
        registrar.dispatch("export", ctx, {"qq_number": "../escape"})
    with pytest.raises(ValidationError):
        registrar.dispatch("inspect", ctx, {"userdata_path": str(tmp_path)})
    assert descriptor["runtime"]["entry_point"]["group"] == "ohmymeme.plugins.v3"
    assert not (ROOT / "payloads").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 文档路径")
def test_redirected_documents(tmp_path, monkeypatch, isolated_defaults):
    # 通过系统路径桩验证文档重定向，不访问本机 QQ 配置。
    import ctypes

    personal = tmp_path / "OneDrive" / "文档"
    public = tmp_path / "公共文档"

    def locate(_owner, folder, _token, _flags, buffer):
        buffer.value = str({0x4005: personal, 0x402E: public}[folder])
        return 0

    monkeypatch.setattr(ctypes.windll.shell32, "SHGetFolderPathW", locate)
    assert isolated_defaults() == (
        personal / "Tencent Files", public / "Tencent" / "QQ" / "UserDataInfo.ini"
    )


def test_default_paths_are_used_for_inspection_and_import(tmp_path):
    # 空配置自动定位已声明的默认目录，导入无需再选择或写入路径引用。
    root, _ = source(tmp_path)
    default, ini = qq._default_paths()
    root.rename(default)
    ini.write_text(f"[UserDataSet]\nUserDataSavePath={default}\n", encoding="utf8")
    context = Context(tmp_path)
    provider = qq.create_plugin()
    result = provider.inspect(context, {})
    assert result["userdata_save_path"] == str(default)
    assert result["ini_path"] == str(ini)
    assert result["candidate_path"] == ""
    assert result["accounts"] == [{"qq": "10001", "nickname": "", "count": 3}]
    assert provider.run_import(context, {"qq_number": "10001"})["imported_ids"] == [101]
    assert all(name == "library.import@1" for name, _, _ in context.calls)
    assert not context.settings


def test_default_probe_skips_unreadable_account(tmp_path, monkeypatch):
    # 一个不可读账号不能阻止返回其他账号与默认目录。
    default, _ = qq._default_paths()
    unreadable = Path(qq.get_emoji_dir(default, "10001"))
    unreadable.mkdir(parents=True)
    Path(qq.get_emoji_dir(default, "10002")).mkdir(parents=True)
    original = Path.iterdir

    def entries(path):
        if path == unreadable:
            raise PermissionError()
        return original(path)

    monkeypatch.setattr(Path, "iterdir", entries)
    result = qq.create_plugin().inspect(Context(tmp_path), {})
    assert result["userdata_save_path"] == str(default)
    assert [row["qq"] for row in result["accounts"]] == ["10002"]


def test_custom_ini_is_a_hint_until_manual_selection(tmp_path):
    # INI 中其他位置的有效账号不能被默认探测静默选中。
    root, _ = source(tmp_path)
    default, ini = qq._default_paths()
    ini.write_text(f"[UserDataSet]\nUserDataSavePath={root}\n", encoding="utf8")
    provider = qq.create_plugin()
    context = Context(tmp_path)
    result = provider.inspect(context, {})
    assert not result["accounts"] and result["candidate_path"] == str(root)
    assert result["userdata_save_path"] == str(default) and not default.exists()
    context.paths = [str(root)]
    provider.pick_path(context, {"field": "userdata_path"})
    result = provider.inspect(context, {})
    assert result["accounts"][0]["qq"] == "10001"
    assert result["userdata_save_path"] == str(root) and not result["candidate_path"]


def test_config_migrations_and_selection(tmp_path):
    rules = load_descriptor(ROOT)["migrations"][0]["rules"]
    assert {rule["source"]: rule["target"] for rule in rules} == {
        "qqnt_ini_path": "ini_path", "qqnt_userdata_path": "userdata_path"
    }
    ctx = Context(tmp_path)
    provider = qq.create_plugin()
    assert provider.pick_path(ctx, {"field": "ini_path"}) == {"cancelled": True}
    assert ctx.calls[-1][2]["filters"] == ["INI 文件 (*.ini)", "所有文件 (*.*)"]
    root, _ = source(tmp_path)
    ctx.paths = [str(root)]
    selected = provider.pick_path(ctx, {"field": "userdata_path"})
    assert selected["display_path"] == str(root)
    grant = ctx.settings["userdata_path"]
    assert grant != str(root) and "grant_id" not in selected
    assert ctx.calls[-1] == ("config@1", "patch", {"patch": {"userdata_path": grant}})
    ctx.paths = []
    assert provider.pick_path(ctx, {"field": "userdata_path"}) == {"cancelled": True}
    assert ctx.settings["userdata_path"] == grant
    reopened = Context(tmp_path, ctx.settings)
    reopened.grants.update(ctx.grants)
    assert provider.inspect(reopened, {})["userdata_save_path"] == str(root)


def test_ini_selection_cannot_replace_selected_userdata(tmp_path):
    root, _ = source(tmp_path)
    ctx = Context(tmp_path, {"userdata_path": str(root)})
    ini = tmp_path / "UserDataInfo.ini"
    candidate = tmp_path / "other"
    ini.write_text(f"[UserDataSet]\nUserDataSavePath={candidate}\n", encoding="utf8")
    ctx.paths = [str(ini)]
    provider = qq.create_plugin()
    selected = provider.pick_path(ctx, {"field": "ini_path"})
    assert selected["candidate_path"] == str(candidate)
    result = provider.inspect(ctx, {})
    assert result["userdata_save_path"] == str(root)
    assert result["candidate_path"] == str(candidate)
    del ctx.grants[ctx.settings["ini_path"]]
    result = provider.inspect(ctx, {})
    assert not result["ini_path"] and not result["candidate_path"]
    assert result["accounts"][0]["qq"] == "10001"
    settings_chosen = [
        arguments["setting"]
        for service, _, arguments in ctx.calls
        if service == "dialog@1"
    ]
    assert settings_chosen == ["ini_path"]


def test_legacy_and_revoked_root_never_fall_back_to_ini(tmp_path):
    root, _ = source(tmp_path)
    ctx = Context(tmp_path)
    ctx.settings["userdata_path"] = str(root)
    with pytest.raises(ValueError, match="migration_required"):
        qq.create_plugin().inspect(ctx, {"fetch_nicknames": False})
    ctx.settings["userdata_path"] = "revoked-root"
    with pytest.raises(KeyError):
        qq.create_plugin().inspect(ctx, {"fetch_nicknames": False})


@pytest.mark.parametrize("encoding", ["gb18030", "utf-8-sig", "utf-16"])
def test_encoding_probe_preserves_chinese(tmp_path, encoding):
    ini = tmp_path / "UserDataInfo.ini"
    ini.write_bytes("[UserDataSet]\nUserDataSavePath=C:\\QQ\n昵称=测试\n".encode(encoding))
    assert qq.get_userdata_save_path(str(ini)) == r"C:\QQ"
    if encoding == "gb18030":
        assert qq.read_file_with_correct_encoding(str(ini)) == "gb18030"


def test_environment_three_states_and_explicit_root_precedence(tmp_path):
    assert qq.get_extract_status(str(tmp_path / "missing"))["error"] == "config"
    assert qq.get_extract_status(
        userdata_save_path=str(tmp_path / "missing")
    )["error"] == "path_missing"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert qq.get_extract_status(userdata_save_path=str(empty))["accounts"] == []
    root, _ = source(tmp_path)
    ctx = Context(tmp_path, {"ini_path": str(tmp_path / "missing.ini"), "userdata_path": str(root)})
    result = qq.create_plugin().inspect(ctx, {})
    assert result["accounts"] == [{"qq": "10001", "nickname": "", "count": 3}]
    assert result["ini_path"] == str(tmp_path / "missing.ini")
    assert [call[0] for call in ctx.calls] == ["resource@1", "resource@1"]


def test_nickname_action_looks_up_only_explicit_authorized_account(tmp_path, monkeypatch):
    root, _ = source(tmp_path)
    ctx = Context(tmp_path, {"userdata_path": str(root)})
    provider = qq.create_plugin()
    lookup = Mock(return_value="合成昵称")
    monkeypatch.setattr(qq, "get_user_nickname", lookup)
    provider.inspect(ctx, {"fetch_nicknames": True})
    with pytest.raises(ValueError, match="授权目录"):
        provider.inspect(ctx, {"fetch_nicknames": True, "qq_number": "99999"})
    lookup.assert_not_called()
    assert provider.inspect(ctx, {"fetch_nicknames": True, "qq_number": "10001"}) == {
        "nickname": "合成昵称"
    }
    lookup.assert_called_once_with(ctx, "10001", allow_network=True)


def test_linked_account_directory_is_not_a_source(tmp_path, monkeypatch):
    root, _ = source(tmp_path)
    monkeypatch.setattr(qq, "_is_link", lambda path: Path(path) == root / "10001")
    assert qq.get_extract_status(userdata_save_path=str(root))["accounts"] == []
    with pytest.raises(FileNotFoundError):
        qq.extract_qq_emojis("10001", str(tmp_path / "out"), str(root))


def test_nickname_network_and_one_hour_plugin_storage(tmp_path, monkeypatch):
    ctx = Context(tmp_path)
    response = io.BytesIO(json.dumps({"nickname": "昵称"}).encode())
    network = Mock(return_value=response)
    monkeypatch.setattr(qq.urllib.request, "urlopen", network)
    monkeypatch.setattr(qq.time, "time", lambda: 100)
    assert qq.get_user_nickname(ctx, "10001") == ""
    network.assert_not_called()
    assert qq.get_user_nickname(ctx, "10001", allow_network=True) == "昵称"
    assert ctx.kv["nickname-10001"]["username_expire_time"] == 3700
    assert qq.get_user_nickname(ctx, "10001") == "昵称"
    assert network.call_count == 1
    assert all(service == "storage@1" for service, _, _ in ctx.calls)


def test_nickname_offline_sentinel(tmp_path, monkeypatch):
    monkeypatch.setattr(
        qq.urllib.request, "urlopen", Mock(side_effect=OSError("offline"))
    )
    assert qq.get_user_nickname(Context(tmp_path), "10001", allow_network=True) == ""


def test_workspace_import_result_rejection_and_no_external_output(tmp_path):
    root, _ = source(tmp_path)
    ctx = Context(tmp_path, {"userdata_path": str(root)})
    result = qq.create_plugin().run_import(ctx, {"qq_number": "10001"})
    assert result["imported_ids"] == [101]
    assert result["copied"] == 1 and result["skipped"] == 2
    assert [call[0] for call in ctx.calls] == ["resource@1", "library.import@1"]
    items = ctx.calls[1][2]["items"]
    assert {item["path"] for item in items} == {
        "qqnt/valid.png", "qqnt/corrupt.png", "qqnt/oversize.png"
    }
    assert "output_dir" not in result
    assert ctx.events[-1]["status"] == "done"


def test_library_dedup_remains_service_owned(tmp_path):
    root, _ = source(tmp_path)
    first = Context(tmp_path, {"userdata_path": str(root)})
    qq.create_plugin().run_import(first, {"qq_number": "10001"})
    first.import_result = {"imported_ids": [], "rejected": 3}
    second = first.workspace / "qqnt"
    # 新任务 workspace 应独立；用新目录模拟下一次任务。
    first.workspace = tmp_path / "second-workspace"
    first.workspace.mkdir()
    result = qq.create_plugin().run_import(first, {"qq_number": "10001"})
    assert result["copied"] == 0 and result["skipped"] == 3
    assert second.exists()


def test_cancel_before_import_never_calls_library(tmp_path):
    root, _ = source(tmp_path)
    ctx = Context(tmp_path, {"userdata_path": str(root)})
    ctx.cancel = True
    with pytest.raises(TaskCancelled):
        qq.create_plugin().run_import(ctx, {"qq_number": "10001"})
    assert all(call[0] != "library.import@1" for call in ctx.calls)
    assert not (ctx.workspace / "qqnt").exists()


def test_cancel_during_copy_never_submits(tmp_path, monkeypatch):
    root, _ = source(tmp_path)
    ctx = Context(tmp_path, {"userdata_path": str(root)})
    original = qq.shutil.copy2
    def copy(src, dst):
        original(src, dst)
        ctx.cancel = True
    monkeypatch.setattr(qq.shutil, "copy2", copy)
    with pytest.raises(TaskCancelled):
        qq.create_plugin().run_import(ctx, {"qq_number": "10001"})
    assert all(call[0] != "library.import@1" for call in ctx.calls)


def test_external_export_requires_current_dialog_and_preserves_non_images(tmp_path):
    root, original = source(tmp_path)
    ctx = Context(tmp_path, {"userdata_path": str(root)})
    provider = qq.create_plugin()
    assert provider.run_export(ctx, {"qq_number": "10001"})["status"] == "cancelled"
    base = tmp_path / "export"
    base.mkdir()
    ctx.paths = [str(base)]
    result = provider.run_export(ctx, {"qq_number": "10001", "fetch_nickname": False})
    output = base / "10001_提取的表情"
    assert result["copied"] == 3
    assert (output / "valid.png").exists()
    assert (output / "corrupt.png").read_bytes() == b"not-image"
    assert (original / "valid").exists()
    assert all(service in ("dialog@1", "resource@1") for service, _, _ in ctx.calls)


@pytest.mark.parametrize("relative", ["", "nested", "..", "../.."])
def test_source_aliases_children_and_parents_refused_before_overwrite(
    tmp_path, relative
):
    root, original = source(tmp_path)
    with pytest.raises(ValueError):
        qq.extract_qq_emojis(
            "10001", str(original / relative), str(root), overwrite=True
        )
    assert (original / "valid").exists()


def test_export_refuses_link_before_clearing(tmp_path, monkeypatch):
    # 模拟 Windows 目录联接，不要求测试机器有创建链接的权限。
    root, _ = source(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    (output / "keep").write_text("keep")
    monkeypatch.setattr(Path, "is_junction", lambda path: path == output)
    with pytest.raises(ValueError, match="目录联接"):
        qq.extract_qq_emojis("10001", str(output), str(root), overwrite=True)
    assert (output / "keep").read_text() == "keep"


def test_export_nonempty_requires_explicit_overwrite(tmp_path):
    root, _ = source(tmp_path)
    output = tmp_path / "output"
    output.mkdir()
    (output / "keep").write_text("keep")
    with pytest.raises(FileExistsError):
        qq.extract_qq_emojis("10001", str(output), str(root))
    assert (output / "keep").exists()
    qq.extract_qq_emojis("10001", str(output), str(root), overwrite=True)
    assert not (output / "keep").exists()


def test_copy_failure_cleans_partial_and_continues(tmp_path, monkeypatch):
    root, _ = source(tmp_path)
    original = qq.shutil.copy2
    def copy(src, dst):
        if Path(src).name == "valid":
            Path(dst).write_bytes(b"partial")
            raise OSError("occupied")
        original(src, dst)
    monkeypatch.setattr(qq.shutil, "copy2", copy)
    result = qq.extract_qq_emojis("10001", str(tmp_path / "out"), str(root))
    assert result["failed"] == 1 and result["copied"] == 2
    assert not (tmp_path / "out/valid").exists()


def test_magic_rename_collision_and_image_filter(tmp_path):
    root, original = source(tmp_path)
    (original / "valid.png").write_bytes(b"existing")
    assert not qq.correct_file_extension(str(original / "valid"))
    assert (original / "valid").exists()
    result = qq.extract_qq_emojis(
        "10001", str(tmp_path / "out"), str(root), image_only=True
    )
    assert result["copied"] == 1 and result["skipped"] == 3
    riff = tmp_path / "riff"
    riff.write_bytes(b"RIFF1234WAVE")
    assert qq.get_actual_extension(riff) is None
    riff.write_bytes(b"RIFF1234WEBP")
    assert qq.get_actual_extension(riff) == "webp"


def test_default_output_strategy_and_factory_independence(tmp_path):
    output = qq.get_default_output_dir(tmp_path, "10001", "invalid:name/..")
    assert output.parent == tmp_path
    assert ":" not in output.name and "/" not in output.name
    assert qq.create_plugin() is not qq.create_plugin()


def test_no_host_or_sibling_imports():
    tree = ast.parse(
        (ROOT / "src/ohmymeme_plugin_qqnt/__init__.py").read_text(encoding="utf-8")
    )
    imports = [
        node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    ] + [
        alias.name for node in ast.walk(tree)
        if isinstance(node, ast.Import) for alias in node.names
    ]
    assert not any(
        value == "ohmymeme" or value.startswith("ohmymeme.")
        or (value.startswith("ohmymeme_plugin_")
            and not value.startswith("ohmymeme_plugin_sdk"))
        for value in imports if value
    )


def test_real_worker_context_and_registrar_import_protocol(tmp_path):
    # 真实 SDK2 上下文只将 IPC 对端替换为桩，核对 uses 和任务身份。
    root, _ = source(tmp_path)
    workspace = tmp_path / "worker-workspace"
    workspace.mkdir()
    descriptor = load_descriptor(ROOT)
    action = next(item for item in descriptor["actions"] if item["id"] == "import")
    channel = Mock()
    def callback(method, params, timeout=None):
        if params["service"] == "resource@1":
            assert params["arguments"] == {"grant_id": "opaque-root", "mode": "read"}
            return {"path": str(root)}
        return {"imported_ids": [9], "rejected": 2}
    channel.call.side_effect = callback
    context = WorkerContext(
        "owned-task", channel, Event(), action["uses"],
        {"workspace": str(workspace), "settings": {"userdata_path": "opaque-root"}},
        permissions=descriptor["permissions"],
    )
    registrar = Registrar(descriptor["actions"], descriptor["services"])
    qq.create_plugin().register(registrar)
    registrar.freeze()
    result = registrar.dispatch("import", context, {"qq_number": "10001"})
    assert result["imported_ids"] == [9]
    name, envelope = channel.call.call_args.args
    assert name == "callback.call"
    assert envelope["task_id"] == "owned-task"
    assert envelope["service"] == "library.import@1"
    assert envelope["method"] == "import_batch"
    assert all(not Path(item["path"]).is_absolute()
               for item in envelope["arguments"]["items"])
    assert channel.notify.call_args.args[1]["value"]["status"] == "done"


@pytest.mark.parametrize("payload", [[], {"nickname": 123}, "invalid-json"])
def test_optional_nickname_bad_network_response_does_not_break_probe(
    tmp_path, monkeypatch, payload
):
    data = json.dumps(payload).encode() if payload != "invalid-json" else b"{"
    monkeypatch.setattr(
        qq.urllib.request, "urlopen", Mock(return_value=io.BytesIO(data))
    )
    assert qq.get_user_nickname(Context(tmp_path), "10001") == ""


@pytest.mark.parametrize("value", [None, {}, {"imported_ids": [True], "rejected": 0},
                                   {"imported_ids": [], "rejected": -1}])
def test_invalid_library_result_is_rejected(tmp_path, value):
    root, _ = source(tmp_path)
    context = Context(tmp_path, {"userdata_path": str(root)})
    context.import_result = value
    with pytest.raises(ValueError, match="invalid_import_result"):
        qq.create_plugin().run_import(context, {"qq_number": "10001"})
    assert context.events[-1]["error_code"] == "qqnt_import_failed"
