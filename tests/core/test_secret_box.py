import base64

import pytest

from ohmymeme.adapters.security.secret_box import decrypt_data, encrypt_data


def test_current_secret_roundtrip_and_wrong_machine_rejection():
    encrypted = encrypt_data("fixture-secret", "fixture-machine")
    assert decrypt_data(encrypted, "fixture-machine") == "fixture-secret"
    assert decrypt_data(encrypted, "other-machine") == ""


def test_runtime_refuses_legacy_xor_bytes():
    encrypted = base64.b64encode(b"0" * 16 + b"legacy-xor-token").decode()
    with pytest.raises(ValueError, match="legacy_data_requires_migration"):
        decrypt_data(encrypted, "fixture-machine")


def test_invalid_secret_does_not_enable_an_unauthenticated_fallback():
    assert decrypt_data("not base64!") == ""
    assert decrypt_data(base64.b64encode(b"short").decode()) == ""
