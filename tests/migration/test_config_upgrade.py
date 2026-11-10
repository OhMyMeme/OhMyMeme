import base64
import hashlib
import json
import threading

import pytest
from tools import migrate_legacy

from ohmymeme.adapters.security import secret_box as crypto
from ohmymeme.adapters.config_store import Config, ConfigCorrupt


def _secret() -> str:
    return hashlib.sha256(b"config-upgrade-fixture").hexdigest()


def _xor_fixture(value, machine_id):
    salt = b"0123456789abcdef"
    key = base64.urlsafe_b64encode(
        hashlib.pbkdf2_hmac("sha256", machine_id.encode(), salt, 600000)
    )
    return base64.b64encode(
        salt + bytes(c ^ key[i % len(key)] for i, c in enumerate(value.encode()))
    ).decode()


def test_historical_config_preserves_known_and_future_fields(
    tmp_path,
):
    # Given: a pre-copy-mode config with an encrypted secret and a future field
    config_path = tmp_path / "config.json"
    custom_cache = tmp_path / "custom-cache"
    config_path.write_text(
        json.dumps(
            {
                "cache_dir": str(custom_cache),
                "copy_resize_enabled": False,
                "s3_secret_key": _xor_fixture(_secret(), migrate_legacy._machine_id()),
                "future_setting": {"enabled": True},
            }
        ),
        encoding="utf-8",
    )

    # When: the current reader migrates and persists the fixture twice
    migrate_legacy._migrate_configuration(
        tmp_path, migrate_legacy._descriptors(migrate_legacy._ROOT / "plugins")
    )
    config = Config(config_path)

    # Then: migration, secret readability, cache semantics and future data persist
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert config.get("s3_secret_key") is None
    stored = json.loads((tmp_path / "plugin-data/sync.s3/settings.json").read_text())
    assert (
        json.loads(crypto.decrypt_data(stored["values"]["secret_key"]["$secret"]))
        == _secret()
    )
    assert config.cache_dir == custom_cache.resolve()
    assert saved["archived_settings"]["future_setting"] == {"enabled": True}


def test_xor_ciphertext_upgraded_before_current_reader():
    # Given: a value written by the historical no-cryptography fallback
    machine_id = "config-fixture-machine"
    ciphertext = _xor_fixture(_secret(), machine_id)

    # When: a cryptography-capable runtime reads the historical ciphertext
    value = crypto.decrypt_data(
        migrate_legacy.reencrypt_legacy_xor(ciphertext, machine_id), machine_id
    )

    # Then: the XOR payload remains readable
    assert value == _secret()


def test_wrong_machine_id_does_not_decrypt_ciphertext():
    # Given: a Fernet ciphertext owned by a different machine identity
    ciphertext = crypto.encrypt_data(_secret(), "config-fixture-machine")

    # When: another machine identity attempts to read it
    value = crypto.decrypt_data(ciphertext, "other-machine")

    # Then: decryption fails deterministically
    assert value == ""


def test_corrupt_json_is_retained_and_open_fails(
    tmp_path,
):
    # Given: an interrupted write left invalid JSON at the authoritative path
    config_path = tmp_path / "config.json"
    original = b'{"hotkey":'
    config_path.write_bytes(original)

    # When/Then: opening fails instead of silently replacing the user's file
    with pytest.raises(ConfigCorrupt, match="invalid configuration JSON"):
        Config(config_path)
    assert config_path.read_bytes() == original


def test_fsync_failure_preserves_original_and_dirty_snapshot(tmp_path, monkeypatch):
    # Given: an existing authoritative configuration and a pending update
    config_path = tmp_path / "config.json"
    original = b'{"hotkey":"old"}\n'
    config_path.write_bytes(original)
    config = Config(config_path)
    config.set("hotkey", "new")
    monkeypatch.setattr(
        "ohmymeme.adapters.config_store.os.fsync",
        lambda _descriptor: (_ for _ in ()).throw(OSError("interrupted write")),
    )

    # When: the temporary snapshot cannot be durably flushed
    with pytest.raises(OSError, match="interrupted write"):
        config.save()

    # Then: callers can retry and the previously committed file is untouched
    assert config_path.read_bytes() == original
    assert not config_path.with_name("config.json.tmp").exists()
    assert config._dirty


def test_concurrent_instances_when_saving_distinct_fields_then_neither_update_is_lost(
    tmp_path,
):
    # Given: two independently loaded configuration instances
    config_path = tmp_path / "config.json"
    first = Config(config_path)
    first.save()
    left = Config(config_path)
    right = Config(config_path)
    barrier = threading.Barrier(2)
    errors = []

    def save_setting(config, key, value):
        config.set(key, value)
        barrier.wait()
        try:
            config.save()
        except OSError as error:
            errors.append(error)

    # When: both instances persist a different update at the same time
    workers = (
        threading.Thread(target=save_setting, args=(left, "hotkey", "Ctrl+Shift+U")),
        threading.Thread(target=save_setting, args=(right, "theme", "light")),
    )
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    # Then: the file remains valid and contains both snapshots
    assert errors == []
    saved = Config(config_path)
    assert saved.get("hotkey") == "Ctrl+Shift+U"
    assert saved.get("theme") == "light"


def test_malformed_or_missing_secret_when_read_then_legacy_access_contract_is_preserved(
    tmp_path,
):
    # Given: historical files with unreadable and absent secret values
    malformed = tmp_path / "malformed.json"
    malformed.write_text('{"s3_secret_key":"not-a-ciphertext"}', encoding="utf-8")
    missing = tmp_path / "missing.json"
    missing.write_text("{}", encoding="utf-8")

    # When: legacy Config readers request those settings
    malformed_config = Config(malformed)
    missing_config = Config(missing)

    # Then: get retains the historical unreadable value while UI export stays blank
    assert malformed_config.get("s3_secret_key") is None
    assert (
        json.loads(malformed.read_text(encoding="utf-8"))["s3_secret_key"]
        == "not-a-ciphertext"
    )
    assert missing_config.get("s3_secret_key") is None
