from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.application.plugin.catalog import PluginCatalog


# 全部安装记录、生命周期与载荷解析均为本地合成替身。
def catalog_fixture(tmp_path, monkeypatch):
    descriptors = {}
    versions = {}
    states = {}
    calls = []

    def add(name, dependencies=(), version="1.0.0"):
        descriptors[name] = {
            "display_name": name,
            "extension_dependencies": list(dependencies),
            "actions": [{"id": "go", "execution": "request"}],
            "contributes": [
                {"id": "open", "point": "main.toolbar", "label": "Go", "action": "go"}
            ],
        }
        versions[name] = version
        states[name] = {
            "effective": True,
            "generation": 1,
            "changing": False,
            "healthy": set(),
            "failures": set(),
        }

    def resolve(name):
        calls.append(name)
        if name not in descriptors:
            raise ValueError("missing")
        return {
            "package_dir": tmp_path / name,
            "version": versions[name],
            "active": "rev",
        }

    monkeypatch.setattr(
        "ohmymeme.application.plugin.catalog.load_descriptor",
        lambda root: descriptors[root.name],
    )
    packages = SimpleNamespace(
        resolve=resolve,
        list=lambda: [{"id": name, "schema_version": 3} for name in descriptors],
    )
    runtime = SimpleNamespace(resolve_descriptor=Mock())
    catalog = PluginCatalog(
        SimpleNamespace(
            get=lambda key, default=None: {"disabled_plugins": []}.get(key, default)
        ),
        packages,
        lambda: runtime,
        lambda: object(),
        lambda name: states.get(
            name,
            {
                "effective": True,
                "generation": 0,
                "changing": False,
                "healthy": set(),
                "failures": set(),
            },
        ),
        lambda: (),
    )
    return catalog, add, states, runtime, calls


def test_dependency_eligibility_and_projection(tmp_path, monkeypatch):
    catalog, add, states, runtime, calls = catalog_fixture(tmp_path, monkeypatch)
    add("a", [{"id": "b", "version": ">=1,<2"}])
    add("b")
    rows = catalog.list_plugins()
    assert all(row["can_use"] for row in rows)
    assert len(rows[0]["point_projection"]["points"]) == 1
    assert rows[0]["extension_dependencies"][0]["reason"] == ""
    assert calls.count("b") == 1
    assert runtime.resolve_descriptor.call_count == 2
    states["b"]["effective"] = False
    row = catalog.status("a")
    assert row["reason"] == "dependency_unavailable"
    assert row["extension_dependencies"][0]["reason"] == "provider_disabled"
    assert row["point_projection"]["points"] == []


@pytest.mark.parametrize(
    "case,reason",
    [
        ("missing", "descriptor_invalid"),
        ("version", "version_mismatch"),
        ("changing", "plugin_changing"),
        ("runtime", "descriptor_invalid"),
    ],
)
def test_dependency_rejects_unavailable(tmp_path, monkeypatch, case, reason):
    catalog, add, states, runtime, _ = catalog_fixture(tmp_path, monkeypatch)
    add("a", [{"id": "b", "version": ">=2" if case == "version" else ">=1"}])
    if case != "missing":
        add("b")
    if case == "changing":
        states["b"]["changing"] = True
    if case == "runtime":
        runtime.resolve_descriptor.side_effect = lambda descriptor, _: (
            (_ for _ in ()).throw(ValueError("missing payload"))
            if descriptor["display_name"] == "b"
            else None
        )
    row = catalog.status("a")
    assert not row["can_use"]
    assert row["extension_dependencies"][0]["reason"] == reason
    assert row["point_projection"]["points"] == []


def test_failed_worker_keeps_static_admission_for_explicit_retry(tmp_path, monkeypatch):
    catalog, add, states, _, _ = catalog_fixture(tmp_path, monkeypatch)
    add("a", [{"id": "b", "version": ">=1"}])
    add("b")
    states["b"]["failures"].add("rev")
    assert catalog.status("a")["can_use"]
    assert catalog.status("b")["can_use"]
    assert catalog.status("b")["runtime_health"] == "failed"


def test_dependency_cycle_rejected_without_repeated_loading(tmp_path, monkeypatch):
    catalog, add, _, _, calls = catalog_fixture(tmp_path, monkeypatch)
    add("a", [{"id": "b", "version": ">=1"}])
    add("b", [{"id": "a", "version": ">=1"}])
    rows = catalog.list_plugins()
    assert all(not row["can_use"] for row in rows)
    assert rows[1]["extension_dependencies"][0]["reason"] == "dependency_cycle"
    assert calls == ["a", "b"]


def test_legacy_dependency_stays_upgrade_required(tmp_path, monkeypatch):
    catalog, add, _, _, _ = catalog_fixture(tmp_path, monkeypatch)
    add("a", [{"id": "old", "version": ">=1"}])
    original = catalog.packages.resolve

    class LegacyError(ValueError):
        reason = "upgrade_required"

    def resolve(name):
        if name == "old":
            raise LegacyError()
        return original(name)

    catalog.packages.resolve = resolve
    row = catalog.status("a")
    assert row["extension_dependencies"][0]["reason"] == "upgrade_required"
    assert not row["can_use"]
