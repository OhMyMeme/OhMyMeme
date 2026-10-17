import hashlib
import importlib
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.app.runtime_imports import RuntimeImportWorker
from ohmymeme.integrations.imports import qqnt, telegram, wechat
from ohmymeme.presentation.desktop import import_workers
from ohmymeme.presentation.desktop import window_manager as desktop
from ohmymeme.presentation.desktop.api import legacy
from sync_backend_fixtures import config_record

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def no_host_plugins(monkeypatch):
    # ZIP-installed providers must never be imported into the host process.
    original = importlib.import_module

    def guarded(name, *args, **kwargs):
        if name.startswith("ohmymeme_plugin_"):
            raise AssertionError("host plugin import: " + name)
        return original(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", guarded)
    monkeypatch.setattr(qqnt, "import_module", guarded)
    monkeypatch.setattr(telegram, "import_module", guarded)
    monkeypatch.setattr(wechat, "import_module", guarded)


def _shell(monkeypatch, response):
    # Mock only native dialogs and the existing query transport.
    config = Mock()
    config.get.side_effect = lambda key, default=None: default
    webui = SimpleNamespace(_cfg=config, _library=Mock())
    worker = Mock()
    worker.query.return_value = response
    monkeypatch.setattr(import_workers, "get_import_worker", Mock(return_value=worker))
    dialog = Mock()
    monkeypatch.setattr(legacy, "_webview_adapter", lambda _: dialog)
    return desktop._LegacySettingsApi(webui, None), config, worker, dialog


@pytest.mark.parametrize("valid", [True, False])
def test_tdata_picker_validates_only_by_rpc(monkeypatch, no_host_plugins, valid):
    # Selection and persistence retain their original Bridge envelopes.
    api, config, worker, dialog = _shell(monkeypatch, {"valid": valid})
    dialog.file_dialog.return_value = ("selected-tdata",)
    result = api.pick_tg_tdata()
    worker.query.assert_called_once_with("inspect", {"tdata_path": "selected-tdata"})
    assert result["ok"] is valid
    if valid:
        assert result["path"] == "selected-tdata"
        config.set.assert_called_once_with("tg_tdata_path", "selected-tdata")
        config.save.assert_called_once_with()
    else:
        config.set.assert_not_called()
        config.save.assert_not_called()


def test_qqnt_default_output_uses_query_and_host_nickname_callback(
    monkeypatch, no_host_plugins
):
    # Sanitization runs in the worker; nickname persistence remains host-owned.
    api, _, worker, _ = _shell(monkeypatch, {"output_dir": "projected-output"})
    assert api.qqnt_default_dir("base", "10001") == {
        "ok": True,
        "dir": "projected-output",
    }
    worker.query.assert_called_once_with(
        "inspect",
        {"mode": "default_output", "base": "base", "qq_number": "10001"},
        nickname_lookup=qqnt.get_user_nickname,
    )


@pytest.mark.parametrize("overlap", [False, True])
@pytest.mark.parametrize("manual", [False, True])
def test_qqnt_start_resolves_source_only_by_rpc(
    tmp_path, no_host_plugins, overlap, manual
):
    # Both INI and manual source choices preserve host overlap admission.
    source = tmp_path / "source"
    output = source if overlap else tmp_path / "output"
    manager = Mock()
    manager.query.return_value = {"emoji_dir": str(source)}
    worker = RuntimeImportWorker(manager, "source.qqnt", None, None, None, None)
    worker.start = Mock(return_value=True)
    config = Mock(cache_dir=tmp_path / "cache")
    values = {"qqnt_ini_path": "selected.ini"}
    if manual:
        values["qqnt_userdata_path"] = "selected-userdata"
    config.get.side_effect = lambda key, default=None: values.get(key, default)
    if overlap:
        with pytest.raises(ValueError, match="源表情目录"):
            worker.start_qqnt("10001", str(output), False, False, config)
        worker.start.assert_not_called()
    else:
        assert worker.start_qqnt("10001", str(output), False, False, config)
        assert worker.start.call_args.args[0]["submit"] is False
    manager.query.assert_called_once_with(
        "source.qqnt",
        "inspect",
        {
            "mode": "source_path",
            "ini_path": "selected.ini",
            "userdata_save_path": "selected-userdata" if manual else None,
            "qq_number": "10001",
        },
        nickname_lookup=None,
    )


@pytest.mark.parametrize("override", [False, True])
@pytest.mark.parametrize(
    "expected", ["", "PLACEHOLDER_UPDATE_ON_RELEASE", "match", "bad"]
)
def test_helper_integrity_is_host_only(
    tmp_path, monkeypatch, no_host_plugins, override, expected
):
    # The development override bypasses missing metadata, never a known mismatch.
    binary = tmp_path / "helper.exe"
    binary.write_bytes(b"helper" * 20000)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    monkeypatch.setattr(wechat.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        wechat, "_WECHAT_KEYFINDER_SHA256",
        {"Windows": digest if expected == "match" else expected},
    )
    monkeypatch.setenv(
        "OHMYMEME_INSECURE_SKIP_HELPER_HASH", "1" if override else "0"
    )
    assert wechat.verify_binary_integrity(binary) is (
        expected == "match"
        or (expected in ("", "PLACEHOLDER_UPDATE_ON_RELEASE") and override)
    )


def _provider(plugin_id, package):
    # Load a single distribution by path without editable-install discovery.
    path = ROOT / "plugins" / plugin_id / "src" / package / "__init__.py"
    spec = importlib.util.spec_from_file_location(package, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_worker_inspection_modes(tmp_path):
    # Narrow inspection modes run real source validation and name sanitization.
    telegram = _provider("source.telegram", "ohmymeme_plugin_telegram")
    assert telegram.create_plugin().inspect(str(tmp_path)) == {"valid": False}
    (tmp_path / "key_datas").write_bytes(b"fixture")
    assert telegram.create_plugin().inspect(str(tmp_path)) == {"valid": True}
    module = _provider("source.qqnt", "ohmymeme_plugin_qqnt")
    provider = module.create_plugin()
    ini = tmp_path / "UserDataInfo.ini"
    ini.write_text(
        "[UserDataSet]\nUserDataSavePath=" + str(tmp_path), encoding="utf-8"
    )
    assert provider.inspect(
        mode="source_path", ini_path=str(ini), qq_number="10001"
    ) == {"emoji_dir": module.get_emoji_dir(str(tmp_path), "10001")}
    assert provider.inspect(
        mode="default_output",
        base=str(tmp_path),
        qq_number="10001",
        nickname_lookup=lambda _: "invalid:name",
    ) == {
        "output_dir": os.path.join(
            str(tmp_path),
            module.sanitize_filename("invalid:name（10001）") + "_提取的表情",
        )
    }
    with pytest.raises(ValueError, match="unknown inspection mode"):
        provider.inspect(mode="execute")


def test_r2_distribution_is_independent(tmp_path, monkeypatch):
    # Execute real R2 code while all sibling-plugin imports are unavailable.
    import builtins

    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        if name.startswith("ohmymeme_plugin_"):
            raise AssertionError("sibling plugin import: " + name)
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    module = _provider("sync.r2", "ohmymeme_plugin_sync_r2")
    backend = module.R2Backend(
        config_record("sync.r2", account_id="account", bucket="bucket", path="prefix"),
        Mock(),
    )
    wire = Mock()
    backend.client = wire
    source = tmp_path / "image"
    source.write_bytes(b"payload")
    assert backend.upload_file(source, "memes/a") is True
    assert wire.put_object.call_args.kwargs["Key"] == "prefix/memes/a"
    body = Mock()
    body.read.return_value = b"download"
    wire.get_object.return_value = {"Body": body}
    target = tmp_path / "download" / "image"
    assert backend.download_file("memes/a", target)
    assert target.read_bytes() == b"download"
    body.close.assert_called_once_with()
    wire.head_object.side_effect = OSError()
    assert backend.file_exists("memes/a")
    assert backend.delete_file("memes/a")
    wire.list_objects_v2.side_effect = [
        {
            "Contents": [{"Key": "prefix/memes/a"}],
            "IsTruncated": True,
            "NextContinuationToken": "next",
        },
        {"Contents": [{"Key": "prefix/memes/b"}], "IsTruncated": False},
    ]
    assert backend.list_files("memes") == ["a", "b"]
    assert wire.list_objects_v2.call_args.kwargs["ContinuationToken"] == "next"
    backend.close()
    backend.close()
    wire.close.assert_called_once_with()


@pytest.mark.parametrize("failed", [False, True])
def test_r2_multipart_completes_or_aborts(tmp_path, failed):
    # Large objects retain bounded parts and abort an unsuccessful upload.
    module = _provider("sync.r2", "ohmymeme_plugin_sync_r2")
    backend = module.R2Backend(
        config_record("sync.r2", account_id="account", bucket="bucket"), Mock()
    )
    wire = Mock()
    backend.client = wire
    wire.create_multipart_upload.return_value = {"UploadId": "upload"}
    wire.upload_part.return_value = {"ETag": "etag"}
    if failed:
        wire.upload_part.side_effect = OSError("wire failed")
    source = tmp_path / "large"
    source.write_bytes(b"x" * (backend.multipart_threshold + 1))
    assert backend.upload_file(source, "memes/large") is not failed
    if failed:
        wire.abort_multipart_upload.assert_called_once_with(
            Bucket="bucket", Key="memes/large", UploadId="upload"
        )
        wire.complete_multipart_upload.assert_not_called()
    else:
        assert wire.upload_part.call_count == 2
        assert wire.complete_multipart_upload.call_args.kwargs["MultipartUpload"] == {
            "Parts": [
                {"ETag": "etag", "PartNumber": 1},
                {"ETag": "etag", "PartNumber": 2},
            ]
        }
        wire.abort_multipart_upload.assert_not_called()


def test_r2_read_failure_and_repeated_listing_token(tmp_path):
    # Error paths close response bodies and reject invalid pagination.
    module = _provider("sync.r2", "ohmymeme_plugin_sync_r2")
    backend = module.R2Backend(
        config_record("sync.r2", account_id="account", bucket="bucket"), Mock()
    )
    wire = Mock()
    backend.client = wire
    body = Mock()
    body.read.side_effect = OSError("read failed")
    wire.get_object.return_value = {"Body": body}
    assert backend.download_file("memes/a", tmp_path / "image") is False
    body.close.assert_called_once_with()
    wire.list_objects_v2.return_value = {
        "IsTruncated": True,
        "NextContinuationToken": "same",
    }
    with pytest.raises(module.SyncError, match="continuation token"):
        backend.list_files("memes")


@pytest.mark.parametrize(
    "plugin,package",
    [
        ("source.qqnt", "ohmymeme_plugin_qqnt"),
        ("source.telegram", "ohmymeme_plugin_telegram"),
        ("sync.r2", "ohmymeme_plugin_sync_r2"),
    ],
)
def test_updated_provider_matches_frozen_staging(plugin, package):
    # Source and frozen fixture carry identical executable code.
    source = ROOT / "plugins" / plugin / "src" / package / "__init__.py"
    frozen = ROOT / "fixtures/plugin-parity/frozen-staging" / package / "__init__.py"
    assert source.read_text(encoding="utf-8") == frozen.read_text(encoding="utf-8")
