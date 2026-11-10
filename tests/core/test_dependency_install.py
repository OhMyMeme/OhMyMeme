import json
import zipfile

import pytest

from ohmymeme.adapters.plugins.package_store import PackageStore, PackageStoreError


@pytest.mark.parametrize(
    "dependencies",
    [{"lock": "dependencies.lock"}, {"lock": "dependencies.lock", "build": []}],
)
def test_sdk3_rejects_install_time_dependency_declarations(tmp_path, dependencies):
    document = {
        "schema_version": 3,
        "id": "vendor.demo",
        "version": "1.0.0",
        "display_name": "Demo",
        "engines": {"host_api": ">=3,<4"},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
                "name": "vendor.demo",
                "value": "demo:create_plugin",
            },
            "payloads": [{"tag": "py3-none-any", "root": "payloads/portable"}],
            "dependencies": dependencies,
        },
        "actions": [],
    }
    archive = tmp_path / "old.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("plugin.json", json.dumps(document))
        handle.writestr("dependencies.lock", '{"schema_version":1,"wheels":[]}')
    store = PackageStore(tmp_path / "data")
    with pytest.raises((PackageStoreError, ValueError)):
        with store.prepare_zip(archive):
            pytest.fail("installation-time dependencies must be rejected")
    assert not store.root.exists()
