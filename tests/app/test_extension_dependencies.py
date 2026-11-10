import hashlib
import json
import zipfile
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.plugins.isolated_runtime import payload_digest
from ohmymeme.adapters.plugins.package_store import PackageStore
from ohmymeme.application.plugin.install import PluginInstaller


@pytest.fixture
def setup_installer(tmp_path):
    payload = tmp_path / "package" / "payloads" / "portable"
    site = payload / "site-packages"
    site.mkdir(parents=True)
    module = site / "demo.py"
    module.write_text("fixture", "utf-8")
    (payload / "inventory.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "files": {
                    "site-packages/demo.py": hashlib.sha256(
                        module.read_bytes()
                    ).hexdigest()
                },
            }
        ),
        "utf-8",
    )
    prepared = SimpleNamespace(
        package_dir=tmp_path / "package",
        plugin_id="vendor.demo",
        revision="revision",
        descriptor={
            "runtime": {
                "payloads": [{"tag": "py3-none-any", "root": "payloads/portable"}]
            }
        },
    )
    packages = Mock()
    packages.prepare_zip.return_value = nullcontext(prepared)
    packages.commit.return_value = {"active": "revision"}
    permissions = Mock()
    runtime = SimpleNamespace(target_tags=lambda: ("py3-none-any",))
    installer = PluginInstaller(
        None,
        packages,
        lambda: runtime,
        lambda *_: nullcontext(),
        permissions,
        Mock(),
        payload_digest,
    )
    return installer, prepared, packages, permissions, module


def test_installer_accepts_complete_payload_without_materialization(setup_installer):
    installer, prepared, packages, permissions, _module = setup_installer
    assert installer.install_zip("fixture.zip") == {"active": "revision"}
    permissions.authorize.assert_called_once_with(
        prepared.plugin_id, prepared.revision, prepared.descriptor
    )
    packages.commit.assert_called_once_with(prepared, source={"kind": "local-zip"})


def test_real_store_installs_complete_sdk3_payload(tmp_path):
    content = b"fixture module"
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
        },
        "actions": [],
    }
    inventory = {
        "schema_version": 1,
        "files": {"site-packages/demo.py": hashlib.sha256(content).hexdigest()},
    }
    archive = tmp_path / "extension.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("plugin.json", json.dumps(document))
        handle.writestr("payloads/portable/inventory.json", json.dumps(inventory))
        handle.writestr("payloads/portable/site-packages/demo.py", content)
    store = PackageStore(tmp_path / "data")
    permissions = Mock()
    installer = PluginInstaller(
        None,
        store,
        lambda: None,
        lambda *_: nullcontext(),
        permissions,
        Mock(),
        payload_digest,
    )
    result = installer.install_zip(archive)
    assert (
        Path(result["package_dir"]) / "payloads/portable/site-packages/demo.py"
    ).read_bytes() == content
    permissions.authorize.assert_called_once()


def test_installer_cancellation_prevents_commit_and_authorization(setup_installer):
    installer, _prepared, packages, permissions, _module = setup_installer
    with pytest.raises(ValueError, match="cancelled"):
        installer.install_zip("fixture.zip", cancelled=lambda: True)
    permissions.authorize.assert_not_called()
    packages.commit.assert_not_called()


@pytest.mark.parametrize("failure", ["missing", "tag", "digest"])
def test_installer_rejects_incomplete_payload(setup_installer, failure):
    installer, prepared, packages, permissions, module = setup_installer
    if failure == "missing":
        prepared.descriptor["runtime"]["payloads"][0]["root"] = "absent"
    elif failure == "tag":
        prepared.descriptor["runtime"]["payloads"][0]["tag"] = "other"
    else:
        module.write_text("modified", "utf-8")
    with pytest.raises(ValueError):
        installer.install_zip("fixture.zip")
    permissions.authorize.assert_not_called()
    packages.commit.assert_not_called()


def test_installer_rejects_old_build_confirmation_argument(setup_installer):
    installer, _prepared, packages, _permissions, _module = setup_installer
    with pytest.raises(TypeError, match="build_confirm"):
        installer.install_zip("fixture.zip", build_confirm=lambda *_: True)
    packages.prepare_zip.assert_not_called()
