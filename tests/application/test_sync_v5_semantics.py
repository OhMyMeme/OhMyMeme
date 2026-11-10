import json
from types import SimpleNamespace

import pytest

from ohmymeme.application.sync import plan, transfer
from ohmymeme.application.sync.backends import ObjectStoreBackend, SyncError
from ohmymeme.domain.manifest import ManifestService, ManifestValidationError


def _v4():
    return {
        "version": 4,
        "memes": [{"filename": "a.png", "sha256": "a" * 64, "sort_order": 0}],
        "collections": [{"name": "group", "filenames": ["a.png"]}],
    }


def test_v4_is_only_converted_on_push_path():
    data = _v4()
    with pytest.raises(ManifestValidationError, match="unsupported_version"):
        ManifestService().parse_data(data)
    converted = plan._parse_push_index(json.dumps(data).encode())
    assert converted["version"] == 5
    assert converted["memes"][0]["dir"] == "group"
    assert transfer.heartbeat_data(converted, {}, ["a.png"])["version"] == 5


def test_push_conversion_does_not_hide_invalid_entries():
    data = _v4()
    data["memes"].append(42)
    with pytest.raises(ManifestValidationError, match="entry_not_object"):
        plan._parse_push_index(json.dumps(data).encode())


def test_push_conversion_rejects_duplicate_json_keys():
    with pytest.raises(ManifestValidationError):
        plan._parse_push_index(b'{"version":4,"version":5}')


def test_fetch_v4_for_push_and_reject_for_pull(tmp_path):
    class Backend:
        def connect(self):
            pass

        def close(self):
            pass

        def file_exists(self, _path):
            return True

        def download_file(self, _path, destination):
            destination.write_text(json.dumps(_v4()), encoding="utf-8")
            return True

    backend = Backend()
    config = SimpleNamespace(data_dir=tmp_path)
    assert plan._fetch_remote_memes(backend, "", config)["a.png"]["dir"] == "group"
    ctx = SimpleNamespace(config=config, backend_factory=lambda: backend)
    with pytest.raises(SyncError, match="迁移.*push"):
        transfer.download_index(ctx, SimpleNamespace(check=lambda: None))


def test_connect_failure_is_not_masked_by_close_failure(tmp_path):
    class Session:
        def call(self, method, **kwargs):
            raise ValueError("private failure")

        def close(self):
            raise ValueError("close failure")

    owner = SimpleNamespace(
        scope=SimpleNamespace(workspace=tmp_path), open=lambda **kwargs: Session()
    )
    backend = ObjectStoreBackend(owner)
    with pytest.raises(SyncError, match="对象存储调用失败: connect"):
        backend.connect()
    assert backend._staging.exists()
