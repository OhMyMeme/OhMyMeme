import json
import os
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from ohmymeme.adapters.plugins.isolated_runtime import (
    IsolatedRuntime,
    IsolatedRuntimeError,
)
from ohmymeme.adapters.plugins.package_store import PackageStore
from ohmymeme.adapters.plugins.runtime.environment import (
    EnvironmentError,
    PythonEnvironments,
)
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.application.plugin.install import PluginInstaller

PLUGIN = "test.managed"


def managed_zip(tmp_path, version, *, extra=None, offline=False):
    descriptor = {
        "schema_version": 3,
        "id": PLUGIN,
        "version": version,
        "display_name": PLUGIN,
        "engines": {"host_api": ">=3.0,<4"},
        "actions": [],
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
                "name": PLUGIN,
                "value": "example:create_plugin",
            },
            "environment": {"code_root": "code", "requirements": ["./local"]},
        },
    }
    if offline:
        descriptor["runtime"].pop("environment")
        descriptor["runtime"]["payloads"] = [
            {"tag": "py3-none-any", "root": "portable"}
        ]
    descriptor.update(extra or {})
    archive = tmp_path / f"{version}.zip"
    with ZipFile(archive, "w") as package:
        package.writestr("plugin.json", json.dumps(descriptor))
        package.writestr("code/example.py", "")
        package.writestr("local/pyproject.toml", "[build-system]\n")
        if offline:
            package.writestr("portable/site-packages/example.py", "")
    return archive


@pytest.fixture
def managed(tmp_path, monkeypatch):
    store = PackageStore(tmp_path)
    environments = PythonEnvironments(
        tmp_path / "environments",
        "python",
        "uv",
        "test",
        "3.12",
        {},
        [],
        store.environment_base,
    )

    def run(_argv, source, path, _cancelled, _operation, _deadline):
        executable = environments.executable(path)
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.touch()
        (path / "resolved.json").write_text("{}", "utf-8")
        (source / "local" / "backend-output").touch()

    monkeypatch.setattr(environments, "_run", run)
    runtime = Mock()
    runtime.target_tags.return_value = ("py3-none-any",)
    runtime.environments.return_value = environments
    installer = PluginInstaller(
        Mock(), store, lambda: runtime, lambda *_: nullcontext(), Mock(), Mock(), Mock()
    )
    return store, environments, installer


def test_managed_build_mutates_only_its_source_copy(tmp_path, managed):
    store, environments, installer = managed
    spec = installer.install_zip(managed_zip(tmp_path, "1.0.0"))
    revision = spec["active"]
    with store.prepare_zip(managed_zip(tmp_path, "1.0.0")) as original:
        # Reinstall must still match the immutable revision fingerprint.
        assert store.commit(original)["active"] == revision
    package = environments.root.parent / "plugins" / PLUGIN / revision
    first, _ = environments.active(PLUGIN, revision)
    with environments.candidate(
        PLUGIN, revision, package, ["./local"], lambda: False
    ) as (second, _):
        assert environments.active(PLUGIN, revision)[0] == first
        assert (
            environments._build_root(second) / "source/local/backend-output"
        ).is_file()
        environments.publish(second)
    assert not (package / "local/backend-output").exists()
    assert not environments._build_root(second).exists()
    assert environments.active(PLUGIN, revision)[0] == second
    assert environments.rollback(PLUGIN, revision)[0] == first


@pytest.mark.parametrize(
    ("layout", "corrupt"), [("legacy", b"{"), ("legacy", b"{}"), ("scoped", b"{")]
)
def test_reinstall_replaces_corrupt_pointer_only_at_package_commit(
    tmp_path, managed, monkeypatch, layout, corrupt
):
    store, environments, installer = managed
    archive = managed_zip(tmp_path, "1.0.0")
    revision = installer.install_zip(archive)["active"]
    original, _ = environments.active(PLUGIN, revision)
    pointer = environments._base_pointer(original.parent, original.name)
    if layout == "legacy":
        pointer.unlink()
        pointer.parent.rmdir()
        resolved = original / "resolved.json"
        record = json.loads(resolved.read_text("utf-8"))
        del record["pointer_layout"]
        resolved.write_text(json.dumps(record), "utf-8")
        pointer = original.parent / "active.json"
    pointer.write_bytes(corrupt)

    def assert_corrupt():
        assert store.environment_base(PLUGIN, revision) == original.name
        assert pointer.read_bytes() == corrupt
        with pytest.raises(EnvironmentError, match="environment_not_ready"):
            environments.active(PLUGIN, revision)

    events = []

    @contextmanager
    def change(plugin_id, reason):
        assert (plugin_id, reason) == (PLUGIN, "install")
        assert_corrupt()
        events.append("drained")
        yield

    monkeypatch.setattr(installer, "change", change)
    assert_corrupt()
    write = store._write_state

    def fail_commit(_state):
        assert events == ["drained"]
        raise OSError("interrupted during package commit")

    monkeypatch.setattr(store, "_write_state", fail_commit)
    with pytest.raises(OSError, match="interrupted"):
        installer.install_zip(archive)
    assert_corrupt()
    assert list(original.parent.glob("*/resolved.json")) == [original / "resolved.json"]
    assert not list(original.parent.glob(".build-*"))

    monkeypatch.setattr(store, "_write_state", write)
    assert installer.install_zip(archive)["active"] == revision
    assert events == ["drained", "drained"]
    recovered, _ = environments.active(PLUGIN, revision)
    assert recovered != original
    assert store.environment_base(PLUGIN, revision) == recovered.name
    assert pointer.read_bytes() == corrupt
    with pytest.raises(EnvironmentError, match="environment_not_ready"):
        environments.rollback(PLUGIN, revision)

    package = store.resolve(PLUGIN)["package_dir"]
    with environments.candidate(PLUGIN, revision, package, [], lambda: False) as (
        next_generation,
        _,
    ):
        environments.publish(next_generation)
    assert environments.active(PLUGIN, revision)[0] == next_generation
    assert environments.rollback(PLUGIN, revision)[0] == recovered


def test_missing_scoped_pointer_directory_does_not_restore_first_generation(
    tmp_path, managed
):
    store, environments, installer = managed
    archive = managed_zip(tmp_path, "1.0.0")
    revision = installer.install_zip(archive)["active"]
    first, _ = environments.active(PLUGIN, revision)
    package = store.resolve(PLUGIN)["package_dir"]
    with environments.candidate(PLUGIN, revision, package, [], lambda: False) as (
        second,
        _,
    ):
        environments.publish(second)
    assert environments.active(PLUGIN, revision)[0] == second

    pointer = environments._base_pointer(first.parent, first.name)
    shutil.rmtree(pointer.parent)
    with pytest.raises(EnvironmentError, match="environment_not_ready"):
        environments.active(PLUGIN, revision)
    assert store.environment_base(PLUGIN, revision) == first.name

    assert installer.install_zip(archive)["active"] == revision
    repaired, _ = environments.active(PLUGIN, revision)
    assert repaired not in (first, second)
    assert store.environment_base(PLUGIN, revision) == repaired.name
    assert not pointer.parent.exists()


@pytest.mark.parametrize("after_commit", [False, True])
def test_first_environment_and_package_share_the_commit(
    tmp_path, managed, monkeypatch, after_commit
):
    store, environments, installer = managed
    original = installer.install_zip(managed_zip(tmp_path, "1.0.0"))["active"]
    archive = managed_zip(tmp_path, "2.0.0")
    with store.prepare_zip(archive) as prepared:
        revision = prepared.revision
    write = store._write_state

    def crash(state):
        if after_commit:
            write(state)
        raise OSError("interrupted during package commit")

    monkeypatch.setattr(store, "_write_state", crash)
    with pytest.raises(OSError, match="interrupted"):
        installer.install_zip(archive)
    reopened = PackageStore(tmp_path)
    assert reopened.resolve(PLUGIN)["active"] == (
        revision if after_commit else original
    )
    fresh = PythonEnvironments(
        environments.root,
        "python",
        "uv",
        "test",
        "3.12",
        {},
        [],
        reopened.environment_base,
    )
    assert fresh.active(PLUGIN, original)[0].is_dir()
    if after_commit:
        path, _ = fresh.active(PLUGIN, revision)
        assert path.name == reopened.environment_base(PLUGIN, revision)
    else:
        with pytest.raises(EnvironmentError, match="environment_not_ready"):
            fresh.active(PLUGIN, revision)
        assert not list(fresh.slot(PLUGIN, revision).iterdir())


@pytest.mark.parametrize("phase", ["before", "after"])
def test_first_environment_survives_abrupt_exit_at_inventory_replace(
    tmp_path, managed, phase
):
    store, environments, installer = managed
    original = installer.install_zip(managed_zip(tmp_path, "1.0.0"))["active"]
    old_path, _ = environments.active(PLUGIN, original)
    archive = managed_zip(tmp_path, "2.0.0")
    with store.prepare_zip(archive) as prepared:
        revision = prepared.revision
    generation = "a" * 32
    path = environments.slot(PLUGIN, revision) / generation
    executable = environments.executable(path)
    executable.parent.mkdir(parents=True)
    executable.touch()
    (path / "resolved.json").write_text(
        json.dumps({"runtime": environments.identity, "requirements": []}), "utf-8"
    )
    build = environments._build_root(path)
    build.mkdir()
    child_temp = tmp_path / "child-staging"
    child_temp.mkdir()
    repo = Path(__file__).resolve().parents[2]
    child = """
import os
import sys
import tempfile
from pathlib import Path

repo, data, archive, generation, phase = sys.argv[1:]
repo, data = Path(repo), Path(data)
sys.path[:0] = [str(repo / 'src'), str(repo / 'packages/plugin-sdk/src')]
from ohmymeme.adapters.plugins.package_store import PackageStore

tempfile.tempdir = str(data / 'child-staging')
store = PackageStore(data)
replace = os.replace

def interrupt_inventory(source, target):
    if Path(target) != store.state_path:
        return replace(source, target)
    if phase == 'after':
        replace(source, target)
    os._exit(73)

with store.prepare_zip(archive) as prepared:
    os.replace = interrupt_inventory
    store.commit(prepared, environment_base=generation)
"""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            child,
            str(repo),
            str(tmp_path),
            str(archive),
            generation,
            phase,
        ],
        cwd=tmp_path,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 73, result.stderr.decode(errors="replace")

    reopened = PackageStore(tmp_path)
    runtime = IsolatedRuntime(tmp_path / "missing-runtime", environments.root)
    runtime.bind_environment_base(reopened.environment_base)
    runtime.recover_environments()
    fresh = PythonEnvironments(
        environments.root,
        revision="test",
        python_version="3.12",
        base=reopened.environment_base,
    )
    assert fresh.active(PLUGIN, original)[0] == old_path
    assert not build.exists()
    if phase == "before":
        assert reopened.resolve(PLUGIN)["active"] == original
        assert reopened.environment_base(PLUGIN, revision) is None
        assert not path.exists()
    else:
        assert reopened.resolve(PLUGIN)["active"] == revision
        assert reopened.environment_base(PLUGIN, revision) == generation
        assert fresh.active(PLUGIN, revision)[0] == path


@pytest.mark.parametrize("installed", [False, True])
def test_legacy_pointer_without_base_is_not_adopted_on_install(
    tmp_path, managed, installed
):
    store, environments, installer = managed
    archive = managed_zip(tmp_path, "1.0.0")
    with store.prepare_zip(archive) as prepared:
        revision = prepared.revision
        if installed:
            store.commit(prepared)
        orphan = environments.slot(PLUGIN, revision) / ("a" * 32)
        executable = environments.executable(orphan)
        executable.parent.mkdir(parents=True)
        executable.touch()
        (orphan / "resolved.json").write_text(
            json.dumps({"runtime": environments.identity}), "utf-8"
        )
        (orphan.parent / "active.json").write_text(
            json.dumps({"generation": orphan.name, "previous": None}), "utf-8"
        )
    with pytest.raises(EnvironmentError, match="environment_not_ready"):
        environments.active(PLUGIN, revision)
    assert bool(store.list()) is installed
    assert store.environment_base(PLUGIN, revision) is None

    assert installer.install_zip(archive)["active"] == revision
    current, _ = environments.active(PLUGIN, revision)
    assert current != orphan
    assert store.environment_base(PLUGIN, revision) == current.name
    assert orphan.is_dir()
    with pytest.raises(EnvironmentError, match="environment_not_ready"):
        environments.rollback(PLUGIN, revision)


@pytest.mark.parametrize("offline", [False, True])
def test_zip_metadata_cannot_set_or_replace_environment_base(
    tmp_path, managed, offline
):
    store, environments, installer = managed
    forged = "a" * 32
    archive = managed_zip(
        tmp_path, "1.0.0", extra={"environment_base": forged}, offline=offline
    )
    first = installer.install_zip(archive)
    revision = first["active"]
    base = store.environment_base(PLUGIN, revision)
    if offline:
        assert base is None
    else:
        assert base is not None and base != forged
    assert installer.install_zip(archive)["active"] == revision
    reopened = PackageStore(tmp_path)
    stored = reopened._read_state()["plugins"][PLUGIN]["versions"][revision]
    assert stored.get("environment_base") == base
    assert ("environment_base" in stored) is not offline
    assert reopened.environment_base(PLUGIN, revision) == base
    if not offline:
        assert environments.active(PLUGIN, revision)[0].name == base


def test_reinstall_replaces_old_inventory_value_copied_from_zip(tmp_path, managed):
    store, environments, installer = managed
    forged = "a" * 32
    archive = managed_zip(tmp_path, "1.0.0", extra={"environment_base": forged})
    with store.prepare_zip(archive) as prepared:
        revision = store.commit(prepared)["active"]
    state = store._read_state()
    state["plugins"][PLUGIN]["versions"][revision]["environment_base"] = forged
    store._write_state(state)
    assert store.environment_base(PLUGIN, revision) is None
    assert installer.install_zip(archive)["active"] == revision
    assert environments.active(PLUGIN, revision)[0].name != forged


def test_recovery_discards_abandoned_builds_keeps_committed_and_waits_for_proof(
    tmp_path, managed, monkeypatch
):
    store, environments, installer = managed
    revision = installer.install_zip(managed_zip(tmp_path, "1.0.0"))["active"]
    committed, _ = environments.active(PLUGIN, revision)
    abandoned = committed.with_name("a" * 32)
    pending = committed.with_name("b" * 32)
    building = committed.with_name("c" * 32)
    for path in (committed, abandoned, pending, building):
        path.mkdir(exist_ok=True)
        build = environments._build_root(path)
        build.mkdir()
        if path == building:
            continue
        (build / "process.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "platform": os.name,
                    "pid": 123,
                    "state": "pending" if path == pending else "drained",
                }
            ),
            "utf-8",
        )

    # This restart has the package store but no Python or uv inventory.
    runtime = IsolatedRuntime(tmp_path / "missing-runtime", environments.root)
    runtime.bind_environment_base(store.environment_base)
    original = PythonEnvironments.candidate_process_drained
    monkeypatch.setattr(
        PythonEnvironments,
        "candidate_process_drained",
        lambda self, path: path != pending and original(self, path),
    )
    runtime.recover_environments()
    assert committed.is_dir() and not environments._build_root(committed).exists()
    assert not abandoned.exists() and not environments._build_root(abandoned).exists()
    assert not building.exists() and not environments._build_root(building).exists()
    assert pending.is_dir() and environments._build_root(pending).exists()
    with pytest.raises(IsolatedRuntimeError, match="environment_cleanup_failed"):
        runtime.environment_removal(PLUGIN)
    monkeypatch.setattr(
        PythonEnvironments, "candidate_process_drained", lambda *_: True
    )
    runtime.environment_removal(PLUGIN)
    assert not pending.exists() and not environments._build_root(pending).exists()
    assert committed.is_dir()


def test_initial_install_keeps_staging_while_cleanup_is_running(
    tmp_path, managed, monkeypatch
):
    store, environments, installer = managed
    installer.coordinator = OperationCoordinator()
    cleanup_entered = threading.Event()
    allow_cleanup = threading.Event()
    saw_terminal_with_thread = threading.Event()
    prepared_roots = []
    prepare = store.prepare_zip
    wait = installer.coordinator.wait

    def observe_package(path):
        prepared = prepare(path)
        prepared_roots.append(prepared.package_dir)
        return prepared

    def observe_wait(task_id, _timeout):
        assert cleanup_entered.wait(5)
        snapshot = wait(task_id, 0.01)
        if snapshot.state != "running" and snapshot.inventory.threads:
            saw_terminal_with_thread.set()
        return snapshot

    def interrupted(_argv, _source, path, _cancelled, operation, _deadline):
        def cleanup():
            cleanup_entered.set()
            assert allow_cleanup.wait(5)
            environments._discard_candidate(path)

        operation.register_temp(cleanup)
        raise EnvironmentError("environment_cleanup_failed")

    monkeypatch.setattr(store, "prepare_zip", observe_package)
    monkeypatch.setattr(installer.coordinator, "wait", observe_wait)
    monkeypatch.setattr(environments, "_run", interrupted)
    errors = []
    archive = managed_zip(tmp_path, "1.0.0")

    def install():
        try:
            installer.install_zip(archive)
        except EnvironmentError as error:
            errors.append(error.reason)

    caller = threading.Thread(target=install)
    caller.start()
    try:
        assert saw_terminal_with_thread.wait(5)
        caller.join(0.1)
        assert caller.is_alive()
        assert prepared_roots[0].is_dir()
    finally:
        allow_cleanup.set()
        caller.join(5)
    assert errors == ["environment_cleanup_failed"]
    assert not prepared_roots[0].exists()
