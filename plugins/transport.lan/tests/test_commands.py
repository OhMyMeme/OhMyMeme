import base64
import hashlib
from copy import deepcopy

import pytest
from lan_fixtures import Context, png
from ohmymeme_plugin_lan import commands
from ohmymeme_plugin_lan.server import LanServer
from ohmymeme_plugin_sdk import TaskCancelled


def handlers(tmp_path):
    # 命令仅依赖插件 server 与模拟公共服务。
    context = Context(tmp_path)
    server = LanServer(context, "0.1.0")
    return server._commands, context, server


@pytest.mark.parametrize("name", [
    "", ".", "..", "../evil.png", "/root.png", "a/b.png", "a\\b.png",
    "~evil.png", "C:evil.png", "a\0.png", 1, None,
])
def test_filename_rejected_before_public_service_or_disk(tmp_path, name):
    command, context, _ = handlers(tmp_path)
    for kind in ("push_file", "pull_file"):
        result = command.dispatch({"cmd": kind, "filename": name, "data": "aaa"})
        assert result == {"ok": False, "error": "非法文件名"}
    assert not context.calls and not list(tmp_path.iterdir())


@pytest.mark.parametrize("encoded", ["", "!!!!", [], 123])
def test_missing_or_invalid_base64_never_writes(tmp_path, encoded):
    command, context, _ = handlers(tmp_path)
    result = command.dispatch({
        "cmd": "push_file", "filename": "one.png", "data": encoded,
    })
    assert result["ok"] is False
    assert not context.calls and not list(tmp_path.iterdir())


def test_64mib_bound_before_decoding_or_disk(tmp_path, monkeypatch):
    command, context, _ = handlers(tmp_path)
    assert commands.MAX_FILE_SIZE == 64 * 1024 * 1024
    monkeypatch.setattr(commands, "MAX_FILE_SIZE", 4)
    result = command.dispatch({
        "cmd": "push_file", "filename": "big.png",
        "data": base64.b64encode(b"0123456789").decode(),
    })
    assert result == {"ok": False, "error": "文件超过大小限制"}
    assert not context.calls and not list(tmp_path.iterdir())


@pytest.mark.parametrize("expected", ["0" * 64, [], "非ascii", False])
def test_invalid_hash_and_types_never_write(tmp_path, expected):
    command, context, _ = handlers(tmp_path)
    result = command.dispatch({
        "cmd": "push_file", "filename": "one.png", "sha256": expected,
        "data": base64.b64encode(png()).decode(),
    })
    assert result == {"ok": False, "error": "文件哈希不一致"}
    assert not context.calls and not list(tmp_path.iterdir())


@pytest.mark.parametrize("data", [b"not image", b"\x89PNG\r\n\x1a\n" + bytes(100)])
def test_non_images_never_land_on_disk(tmp_path, data):
    command, context, _ = handlers(tmp_path)
    result = command.dispatch({
        "cmd": "push_file", "filename": "fake.png",
        "data": base64.b64encode(data).decode(),
    })
    assert result["ok"] is False
    assert "图片解析" in result["error"]
    assert not context.calls and not list(tmp_path.iterdir())


@pytest.mark.parametrize("mode", ["import", "dedup", "rejected", "bad-result"])
def test_push_file_to_relative_sink_and_identity_filename_mapping(tmp_path, mode):
    command, context, _ = handlers(tmp_path)
    if mode == "dedup":
        context.import_result = {"imported_ids": [], "rejected": 0}
    if mode == "rejected":
        context.import_result = {"imported_ids": [], "rejected": 1}
    if mode == "bad-result":
        context.import_result = {"imported_ids": [True], "rejected": 0}
    data = png()
    digest = hashlib.sha256(data).hexdigest()
    result = command.dispatch({
        "cmd": "push_file", "filename": "original.png", "sha256": digest,
        "data": base64.b64encode(data).decode(),
    })
    if mode == "import":
        assert result == {"ok": True, "filename": digest[:16] + ".png"}
        assert context.snapshot["memes"][0]["dir"] == ""
    elif mode == "dedup":
        assert result == {"ok": True, "dedup": True}
    else:
        assert result["ok"] is False
    assert context.imports == [data]
    assert not list(tmp_path.rglob("*.png"))
    call = next(call for call in context.calls if call[0] == "library.import@1")
    assert call[1] == "import_batch"
    assert call[2]["items"][0]["path"].startswith("uploads/")
    assert call[2]["items"][0]["original_name"] == "original.png"
    descriptions = [call for call in context.calls if call[1] == "describe"]
    assert descriptions == (
        [("library@1", "describe", {"ids": [101]})] if mode == "import" else []
    )


def test_pull_file_public_export_bytes_and_cleanup(tmp_path):
    command, context, _ = handlers(tmp_path)
    result = command.dispatch({"cmd": "pull_file", "filename": "one.png"})
    assert result["ok"] is True and result["filename"] == "one.png"
    assert base64.b64decode(result["data"]) == png()
    assert context.calls == [("library@1", "export_file", {"filename": "one.png"})]
    assert not list(tmp_path.iterdir())


def test_stg3_transformed_hash_uses_real_identity_filename(tmp_path):
    from io import BytesIO

    from PIL import Image

    command, context, _ = handlers(tmp_path)
    stream = BytesIO()
    Image.new("RGB", (2, 2), "red").save(stream, "GIF", comment=b"STG3 mock")
    uploaded = stream.getvalue()
    actual = png()
    actual_hash = hashlib.sha256(actual).hexdigest()
    assert b"STG3" in uploaded
    assert hashlib.sha256(uploaded).hexdigest() != actual_hash
    def transform(arguments, timeout):
        assert (tmp_path / arguments["items"][0]["path"]).read_bytes() == uploaded
        context.assets[101] = {
            "id": 101, "filename": "decoded-original.png",
            "sha256": actual_hash, "size": len(actual),
        }
        return {"imported_ids": [101], "rejected": 0}
    context.handlers[("library.import@1", "import_batch")] = transform
    context.handlers[("library@1", "snapshot")] = (
        lambda args, timeout: pytest.fail("must not guess filename from snapshot")
    )
    context.handlers[("library@1", "snapshot_file")] = (
        lambda args, timeout: pytest.fail("must not guess filename from snapshot")
    )
    result = command.dispatch({
        "cmd": "push_file", "filename": "stego.gif",
        "data": base64.b64encode(uploaded).decode(),
    })
    assert result == {"ok": True, "filename": "decoded-original.png"}
    assert context.calls[-1] == ("library@1", "describe", {"ids": [101]})
    assert not list(tmp_path.rglob("*.gif"))


@pytest.mark.parametrize("case", [
    "unavailable", "not-object", "missing-assets", "wrong-assets-type",
    "empty", "wrong-id", "bool-id", "unsafe-name", "duplicate",
    "bad-size", "bool-size", "bad-hash", "non-object-asset",
])
def test_push_file_invalid_or_missing_description_fails_without_guess(tmp_path, case):
    command, context, _ = handlers(tmp_path)
    asset = {
        "id": 101, "filename": "actual.png",
        "sha256": hashlib.sha256(png()).hexdigest(), "size": len(png()),
    }
    def describe(arguments, timeout):
        assert arguments == {"ids": [101]}
        if case == "unavailable":
            raise ValueError("unsupported_service_method")
        if case == "not-object":
            return []
        if case == "missing-assets":
            return {}
        if case == "wrong-assets-type":
            return {"assets": {}}
        if case == "empty":
            return {"assets": []}
        if case == "wrong-id":
            asset["id"] = 102
        if case == "bool-id":
            asset["id"] = True
        if case == "unsafe-name":
            asset["filename"] = "../private.png"
        if case == "bad-size":
            asset["size"] = -1
        if case == "bool-size":
            asset["size"] = True
        if case == "bad-hash":
            asset["sha256"] = "invalid"
        return {"assets": (
            [asset, asset] if case == "duplicate" else
            [None] if case == "non-object-asset" else [asset]
        )}
    context.handlers[("library@1", "describe")] = describe
    result = command.dispatch({
        "cmd": "push_file", "filename": "original.png",
        "data": base64.b64encode(png()).decode(),
    })
    assert result["ok"] is False and "filename" not in result
    assert "已导入" in result["error"]
    assert not any(call[1] in ("snapshot", "snapshot_file") for call in context.calls)
    assert not list(tmp_path.rglob("*.png"))


@pytest.mark.parametrize("ids", [[0], [-1], [101, 102]])
def test_push_file_invalid_import_identity_never_describes(tmp_path, ids):
    command, context, _ = handlers(tmp_path)
    context.import_result = {"imported_ids": ids, "rejected": 0}
    result = command.dispatch({
        "cmd": "push_file", "filename": "original.png",
        "data": base64.b64encode(png()).decode(),
    })
    assert result["ok"] is False and "filename" not in result
    assert not any(
        call[1] in ("describe", "snapshot", "snapshot_file") for call in context.calls
    )
    assert not list(tmp_path.rglob("*.png"))


@pytest.mark.parametrize("case", ["path", "hash", "size", "oversize", "missing"])
def test_public_export_failure_or_unsafe_path_is_rejected(tmp_path, case):
    command, context, _ = handlers(tmp_path)
    def export(arguments, timeout):
        path = tmp_path / "export.png"
        path.write_bytes(png())
        return {
            "path": "../outside.png" if case == "path" else path.name,
            "size": (commands.MAX_FILE_SIZE + 1 if case == "oversize" else
                     1 if case == "size" else len(png())),
            "sha256": "0" * 64 if case == "hash" else hashlib.sha256(png()).hexdigest(),
        }
    if case != "missing":
        context.handlers[("library@1", "export_file")] = export
    filename = "missing.png" if case == "missing" else "one.png"
    result = command.dispatch({"cmd": "pull_file", "filename": filename})
    assert result["ok"] is False and "data" not in result
    if case in ("hash", "size", "oversize"):
        assert not list(tmp_path.iterdir())


def test_pull_and_push_manifest_keep_v1_envelope_and_order(tmp_path):
    command, context, _ = handlers(tmp_path)
    manifest = {"version": 4, "memes": [
        {"filename": "second.png", "sha256": "b" * 64, "sort_order": 0},
        {"filename": "first.png", "sha256": "a" * 64, "sort_order": 1},
    ], "collections": []}
    result = command.dispatch({"cmd": "push_manifest", "manifest": manifest})
    assert result == {"ok": True, "local_count": 2}
    pulled = command.dispatch({"cmd": "pull_manifest"})
    assert pulled == {"ok": True, "manifest": manifest}
    service, method, arguments = context.calls[0]
    assert (service, method) == ("library@1", "apply_metadata_file")
    assert set(arguments) == {"path"} and arguments["path"].endswith(".json")
    assert not list(tmp_path.glob("*.json"))
    assert command.dispatch({"cmd": "push_manifest", "manifest": []})["ok"] is False


def test_ping_unknown_and_exception_do_not_leak_secrets(tmp_path):
    command, context, _ = handlers(tmp_path)
    assert command.dispatch({"cmd": "ping"}) == {"ok": True, "ver": "0.1.0"}
    assert command.dispatch({"cmd": []})["ok"] is False
    assert command.dispatch({"cmd": "unknown-command"})["ok"] is False
    context.handlers[("library@1", "snapshot_file")] = (
        lambda args, timeout: (_ for _ in ()).throw(RuntimeError("secret-value"))
    )
    result = command.dispatch({"cmd": "pull_manifest"})
    assert result["ok"] is False and "secret-value" not in repr(result)


@pytest.mark.parametrize("include", [False, True])
def test_transfer_export_flattens_only_migrations_and_hides_secrets(tmp_path, include):
    command, context, server = handlers(tmp_path)
    server.allow_secret_config = include
    result = command.dispatch({"cmd": "get_config"})
    assert result["ok"] is True
    assert result["config"]["old_port"] == 9000
    assert result["config"]["lan_port"] == 17852
    assert ("old_key" in result["config"]) is include
    assert ("lan_secret" in result["config"]) is include
    assert result["config"]["profile"] == {"display_name": "desktop"}
    assert context.calls[-1] == (
        "settings.transfer@1", "export", {"include_secrets": include}
    )
    assert "data_dir" not in result["config"]


@pytest.mark.parametrize("include", [False, True])
@pytest.mark.parametrize("secret", ["replacement", ""])
def test_transfer_apply_splits_namespaces_and_explicit_secret_patches(
    tmp_path, include, secret
):
    command, context, server = handlers(tmp_path)
    server.allow_secret_config = include
    result = command.dispatch({"cmd": "send_config", "config": {
        "theme": "light", "old_port": 8000, "old_key": secret,
        "lan_secret": "new-connection-secret",
    }})
    assert result == {"ok": True}
    assert context.calls[0] == (
        "settings.transfer@1", "export", {"include_secrets": False}
    )
    patch = context.calls[-1][2]
    assert patch["base"] == {"theme": "light"}
    assert patch["include_secrets"] is include
    assert "approved" not in patch
    assert patch["plugins"]["example.adapter"]["port"] == 8000
    if include:
        expected = (
            {"operation": "set", "value": secret} if secret else
            {"operation": "clear"}
        )
        assert patch["plugins"]["example.adapter"]["credentials"]["key"] == expected
        assert patch["plugins"]["transport.lan"]["secret"] == {
            "operation": "set", "value": "new-connection-secret"
        }
    else:
        assert "credentials" not in patch["plugins"]["example.adapter"]
        assert "transport.lan" not in patch["plugins"]


@pytest.mark.parametrize("config", [
    {"data_dir": "private"}, {"cache_dir": "private"},
    {"backup_dir": "private"}, {"unknown": True}, {"plugins": {}},
])
def test_transfer_unknown_or_private_flat_fields_are_ignored_before_apply(
    tmp_path, config
):
    command, context, _ = handlers(tmp_path)
    assert command.dispatch({"cmd": "send_config", "config": config}) == {"ok": True}
    assert context.calls[-1] == ("settings.transfer@1", "apply", {
        "base": {}, "plugins": {}, "include_secrets": False,
    })


def test_transfer_nonobject_config_still_rejected(tmp_path):
    command, context, _ = handlers(tmp_path)
    assert command.dispatch({"cmd": "send_config", "config": []})["ok"] is False
    assert not any(call[1] == "apply" for call in context.calls)


@pytest.mark.parametrize("unknown", [
    {"older_peer_option": True}, {"../cache_dir": "/private"},
    {"/absolute/path": {"operation": "set", "value": "private"}},
    {"unlisted.secret": "must-not-persist", "\u0000path": "private"},
])
def test_transfer_known_fields_survive_unknown_peer_fields_and_secret_filter(
    tmp_path, unknown
):
    command, context, _ = handlers(tmp_path)
    result = command.dispatch({"cmd": "send_config", "config": {
        "theme": "light", "old_port": 8000, "old_key": "not-authorized",
        "lan_secret": "not-authorized", **unknown,
    }})
    assert result == {"ok": True}
    assert context.calls[-1] == ("settings.transfer@1", "apply", {
        "base": {"theme": "light"}, "plugins": {"example.adapter": {"port": 8000}},
        "include_secrets": False,
    })


@pytest.mark.parametrize("include", [False, True])
def test_transfer_undeclared_secret_is_never_forwarded(tmp_path, include):
    command, context, server = handlers(tmp_path)
    server.allow_secret_config = include
    assert command.dispatch({"cmd": "send_config", "config": {
        "theme": "light", "undeclared_credential": "must-not-persist",
    }}) == {"ok": True}
    assert context.calls[-1][2] == {
        "base": {"theme": "light"}, "plugins": {}, "include_secrets": include,
    }


def test_transfer_known_invalid_value_still_reaches_strict_host_validation(tmp_path):
    command, context, _ = handlers(tmp_path)
    def reject(arguments, timeout):
        assert arguments == {
            "base": {}, "plugins": {"example.adapter": {"port": "not-an-integer"}},
            "include_secrets": False,
        }
        raise ValueError("known field schema rejected")
    context.handlers[("settings.transfer@1", "apply")] = reject
    result = command.dispatch({"cmd": "send_config", "config": {
        "old_port": "not-an-integer", "older_peer_option": True,
    }})
    assert result["ok"] is False
    assert any(call[1] == "apply" for call in context.calls)


def test_transfer_no_secret_export_for_mapping_and_no_approval_bypass(tmp_path):
    command, context, server = handlers(tmp_path)
    server.allow_secret_config = True
    def deny(arguments, timeout):
        assert arguments["include_secrets"] is True and "approved" not in arguments
        raise ValueError("secret grant denied: private-token")
    context.handlers[("settings.transfer@1", "apply")] = deny
    result = command.dispatch({"cmd": "send_config", "config": {"old_key": "new"}})
    assert result["ok"] is False and "private-token" not in repr(result)


def test_selection_projection_roundtrip_uses_anonymous_field_and_raw_alias(tmp_path):
    command, context, _ = handlers(tmp_path)
    context.projection["selection"] = {"retired_store": "secure-alias"}
    exported = command.dispatch({"cmd": "get_config"})
    assert exported["config"]["retired_store"] == "secure-alias"
    result = command.dispatch({"cmd": "send_config", "config": {
        "retired_store": "different-service-alias", "theme": "light",
    }})
    assert result == {"ok": True}
    assert context.calls[-1] == ("settings.transfer@1", "apply", {
        "base": {"theme": "light"}, "plugins": {}, "include_secrets": False,
        "selection": {"retired_store": "different-service-alias"},
    })


def test_selection_fields_route_incoming_choice_when_nothing_selected(tmp_path):
    command, context, _ = handlers(tmp_path)
    context.projection["selection"] = {}
    context.projection["selection_fields"] = ["retired_store"]
    exported = command.dispatch({"cmd": "get_config"})
    assert "retired_store" not in exported["config"]
    result = command.dispatch({"cmd": "send_config", "config": {
        "retired_store": "secure-alias",
    }})
    assert result == {"ok": True}
    assert context.calls[-1][2] == {
        "base": {}, "plugins": {}, "include_secrets": False,
        "selection": {"retired_store": "secure-alias"},
    }


def test_old_three_key_projection_does_not_add_selection_argument(tmp_path):
    _, context, _ = handlers(tmp_path)
    exported = commands.flatten_settings(context.projection, False)
    assert exported["old_port"] == 9000
    assert "old_key" not in exported
    assert commands.split_settings({"theme": "light"}, context.projection, False) == {
        "base": {"theme": "light"}, "plugins": {}, "include_secrets": False,
    }


@pytest.mark.parametrize("extra", [
    {"selection": None}, {"selection": []},
    {"selection": {"retired_store": 1}},
    {"selection": {"retired_store": True}}, {"selection": {1: "alias"}},
    {"selection": {"": "alias"}},
    {"selection_fields": None}, {"selection_fields": "retired_store"},
    {"selection_fields": [1]}, {"selection_fields": [""]},
    {"selection_fields": ["retired_store", "retired_store"]},
    {"selection": {"theme": "alias"}},
    {"selection": {"old_key": "alias"}},
    {"selection_fields": ["theme"]}, {"selection_fields": ["old_port"]},
])
def test_selection_projection_rejects_bad_types_and_conflicts(tmp_path, extra):
    _, context, _ = handlers(tmp_path)
    context.projection.update(extra)
    for include in (False, True):
        with pytest.raises(ValueError):
            commands.flatten_settings(context.projection, include)
        with pytest.raises(ValueError):
            commands.split_settings({}, context.projection, include)


@pytest.mark.parametrize("value", [1, True, None, {}, []])
def test_selection_incoming_nonstring_never_reaches_apply(tmp_path, value):
    command, context, _ = handlers(tmp_path)
    context.projection["selection_fields"] = ["retired_store"]
    result = command.dispatch({"cmd": "send_config", "config": {
        "retired_store": value,
    }})
    assert result["ok"] is False
    assert not any(call[1] == "apply" for call in context.calls)


def test_selection_allowlist_does_not_forward_unknown_flat_fields(tmp_path):
    command, context, _ = handlers(tmp_path)
    context.projection["selection_fields"] = ["retired_store"]
    result = command.dispatch({"cmd": "send_config", "config": {
        "unlisted_choice": "secure-alias", "retired_store": "declared-alias",
    }})
    assert result == {"ok": True}
    assert context.calls[-1][2] == {
        "base": {}, "plugins": {}, "include_secrets": False,
        "selection": {"retired_store": "declared-alias"},
    }


def test_malformed_or_conflicting_mappings_fail_closed(tmp_path):
    _, context, _ = handlers(tmp_path)
    projection = deepcopy(context.projection)
    projection["mappings"].append(projection["mappings"][0])
    with pytest.raises(ValueError):
        commands.flatten_settings(projection, True)
    projection = deepcopy(context.projection)
    projection["mappings"][0]["target"] = ""
    with pytest.raises(ValueError):
        commands.split_settings({"old_port": 1}, projection, False)


def test_cancel_never_submits_or_exports(tmp_path):
    context = Context(tmp_path, cancelled=lambda: True)
    command = LanServer(context, "0.1.0")._commands
    with pytest.raises(TaskCancelled):
        command.dispatch({"cmd": "pull_manifest"})
    assert not context.calls
