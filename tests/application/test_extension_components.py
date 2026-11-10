from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.filesystem.plugin_workspace import FilesystemPluginWorkspaces
from ohmymeme.adapters.plugins.github_source import GithubSource
from ohmymeme.adapters.plugins.isolated_runtime import payload_digest
from ohmymeme.adapters.plugins.package_store import PackageStore
from ohmymeme.adapters.plugins.permissions import PermissionStore
from ohmymeme.adapters.plugins.service_files import PluginFiles
from ohmymeme.adapters.plugins.settings_store import PluginSettingsStore
from ohmymeme.adapters.plugins.storage import StorageService
from ohmymeme.adapters.sqlite.events import EventStore
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.plugin.host import ExtensionHost
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.application.plugin.catalog import PluginCatalog
from ohmymeme.application.plugin.connections import PluginConnections
from ohmymeme.application.plugin.install import PluginInstaller


def _host(config, *args, **kwargs):
    return ExtensionHost(
        config,
        *args,
        packages=PackageStore(config.data_dir),
        settings=PluginSettingsStore(config.data_dir),
        permissions=PermissionStore(config.data_dir),
        storage_factory=StorageService,
        workspace_factory=FilesystemPluginWorkspaces(config.data_dir),
        service_files=PluginFiles(),
        **kwargs,
    )


def test_host_uses_explicit_store_and_storage_factory(tmp_path):
    config = Config(tmp_path / "config.json", tmp_path / "data")
    packages = PackageStore(config.data_dir)
    settings = PluginSettingsStore(config.data_dir)
    permissions = PermissionStore(config.data_dir)
    storage = Mock()
    factory = Mock(return_value=storage)
    host = ExtensionHost(
        config,
        Mock(),
        lambda: None,
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
        packages=packages,
        settings=settings,
        permissions=permissions,
        storage_factory=factory,
        workspace_factory=FilesystemPluginWorkspaces(config.data_dir),
        service_files=PluginFiles(),
    )
    assert host.packages is packages
    assert host.settings is settings
    assert host.permissions is permissions
    assert host.services._storage_service is storage
    assert factory.call_args.args[0] is settings
    with pytest.raises(TypeError):
        ExtensionHost(config, Mock(), lambda: None)


def test_catalog_projects_state_without_starting_worker(tmp_path, monkeypatch):
    # 静态目录只读取声明和注入的生命周期快照。
    descriptor = {"display_name": "Example", "runtime": {}}
    packages = SimpleNamespace(
        resolve=lambda _: {"package_dir": tmp_path, "version": "1", "active": "rev"},
        list=lambda: [{"id": "third.party", "schema_version": 3}],
    )
    monkeypatch.setattr(
        "ohmymeme.application.plugin.catalog.load_descriptor", lambda _: descriptor
    )
    runtime = SimpleNamespace(resolve_descriptor=Mock())
    catalog = PluginCatalog(
        SimpleNamespace(get=lambda _key, default=None: default),
        packages,
        lambda: runtime,
        lambda: object(),
        lambda _: {
            "effective": True,
            "generation": 4,
            "changing": False,
            "healthy": frozenset({"rev"}),
            "failures": frozenset(),
        },
        lambda: ("py3-none-any",),
    )
    row = catalog.list_plugins()[0]
    assert row["can_use"] and row["runtime_health"] == "ready"
    assert row["generation"] == 4
    runtime.resolve_descriptor.assert_called_once()


def test_catalog_localizes_projection_without_mutating_descriptor(
    tmp_path, monkeypatch
):
    raw = {
        "display_name": "Default",
        "runtime": {},
        "settings": {
            "schema": {"properties": {"folder": {"type": "string", "title": "Folder"}}}
        },
        "locales": {
            "zh-CN": {"display_name": "本地名称", "settings": {"folder": "目录"}}
        },
    }
    packages = SimpleNamespace(
        resolve=lambda _: {"package_dir": tmp_path, "version": "1", "active": "rev"}
    )
    monkeypatch.setattr(
        "ohmymeme.application.plugin.catalog.load_descriptor", lambda _: raw
    )
    catalog = PluginCatalog(
        SimpleNamespace(get=lambda _key, default=None: default),
        packages,
        lambda: SimpleNamespace(resolve_descriptor=Mock()),
        lambda: object(),
        lambda _: {
            "effective": True,
            "generation": 0,
            "changing": False,
            "healthy": frozenset(),
            "failures": frozenset(),
        },
        lambda: ("py3-none-any",),
    )
    row = catalog.status("third.party")
    assert row["label"] == "本地名称"
    assert (
        row["descriptor"]["settings"]["schema"]["properties"]["folder"]["title"]
        == "目录"
    )
    assert catalog.descriptor("third.party")[2]["display_name"] == "Default"


def test_connection_reference_checks_service_and_arguments():
    # 精确服务和 schema 校验不依赖插件品牌。
    descriptor = {
        "services": [
            {
                "id": "store",
                "protocol": "object-store",
                "version": 1,
                "open_schema": {"type": "object", "additionalProperties": False},
            }
        ]
    }
    catalog = SimpleNamespace(descriptor=lambda _: ({}, None, descriptor))
    connections = PluginConnections(
        None, None, None, catalog, lambda f: f(), lambda _: False, lambda _: None
    )
    valid = {"plugin_id": "third.party", "service_id": "store", "arguments": {}}
    assert connections.reference(valid) == valid
    with pytest.raises(ValueError, match="service_not_declared"):
        connections.reference({**valid, "service_id": "missing"})
    with pytest.raises(ValueError):
        connections.reference({**valid, "arguments": {"unexpected": True}})


def test_install_prepares_before_lifecycle_and_commits(monkeypatch, tmp_path):
    # 物化成功后才进入版本变更门禁；依赖数据由准备结果决定。
    events = []
    (tmp_path / "payload" / "site-packages").mkdir(parents=True)
    prepared = SimpleNamespace(
        plugin_id="third.party",
        package_dir=tmp_path,
        revision="rev",
        descriptor={
            "runtime": {"payloads": [{"tag": "py3-none-any", "root": "payload"}]}
        },
    )

    @contextmanager
    def prepare(_path):
        events.append("prepare")
        yield prepared

    @contextmanager
    def change(plugin_id, reason):
        events.append((plugin_id, reason))
        yield

    packages = SimpleNamespace(
        prepare_zip=prepare, commit=lambda *_args, **_kwargs: events.append("commit")
    )
    installer = PluginInstaller(
        SimpleNamespace(data_dir=tmp_path),
        packages,
        lambda: None,
        change,
        SimpleNamespace(authorize=lambda *_: None),
        lambda *_: None,
        lambda _: "digest",
    )
    installer.install_zip("unused.zip")
    assert events == ["prepare", ("third.party", "install"), "commit"]


def test_event_ack_requires_channel_generation_and_token(tmp_path, monkeypatch):
    # 伪造插件身份、旧代次及过期 token 均不能确认投递。
    config = Config(tmp_path / "config.json", tmp_path / "data")
    executor = SimpleNamespace(notify_event=Mock(return_value=True))
    host = _host(
        config,
        Mock(),
        lambda: None,
        executor=executor,
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
    )
    store = SimpleNamespace(
        claim=Mock(
            return_value={
                "event_id": "one",
                "token": "secret",
                "topic": "x",
                "occurred_at": 1,
                "payload": {},
            }
        ),
        ack=Mock(return_value=True),
    )
    host.bind_event_store(store)
    assert host.event_subscribers("x") == []
    monkeypatch.setattr(host, "_plugin_busy", lambda _: True)
    descriptor = {"permissions": {"events": ["x"]}}
    host.bind_confirm_permissions(lambda *_: True)
    host.permissions.authorize("third.party", "rev", descriptor)
    monkeypatch.setattr(
        host, "descriptor", lambda _: ({"active": "rev"}, tmp_path, descriptor)
    )
    monkeypatch.setattr(
        host, "status", lambda _: {"can_use": True, "descriptor": descriptor}
    )
    monkeypatch.setattr(
        host,
        "list_plugins",
        lambda: [{"id": "third.party", "can_use": True, "descriptor": descriptor}],
    )
    assert host.pump_event("third.party")
    assert not host.acknowledge_event(
        "other.party", 0, {"event_id": "one", "token": "secret"}
    )
    assert not host.acknowledge_event(
        "third.party", 1, {"event_id": "one", "token": "secret"}
    )
    assert not host.acknowledge_event("third.party", 0, {"event_id": "one"})
    assert not host.acknowledge_event(
        "third.party", 0, {"event_id": "one", "token": "old"}
    )
    host.worker_notify(
        "third.party", "event.ack", {"event_id": "one", "token": "secret"}, 0
    )
    store.ack.assert_called_once_with("third.party", "one", "secret")


def test_claimed_event_rechecks_grant_without_claim(tmp_path, monkeypatch):
    host = _host(
        Config(tmp_path / "config.json", tmp_path / "data"),
        Mock(),
        lambda: None,
        executor=SimpleNamespace(notify_event=Mock(return_value=True)),
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
    )
    store = SimpleNamespace(claim=Mock(), ack=Mock(return_value=True))
    host.bind_event_store(store)
    descriptor = {"permissions": {"events": ["x"]}, "actions": []}
    monkeypatch.setattr(host, "_plugin_busy", lambda _: True)
    monkeypatch.setattr(
        host, "descriptor", lambda _: ({"active": "rev"}, tmp_path, descriptor)
    )
    monkeypatch.setattr(
        host,
        "list_plugins",
        lambda: [{"id": "third.party", "can_use": True, "descriptor": descriptor}],
    )
    event = {"event_id": "one", "token": "secret", "topic": "x", "payload": {}}
    assert not host.pump_claimed_event("third.party", event)
    host.bind_confirm_permissions(lambda *_: True)
    host.permissions.authorize("third.party", "rev", descriptor)
    assert host.pump_claimed_event("third.party", event)
    store.claim.assert_not_called()
    assert host.automation_snapshot()[0]["authorized_events"] == ["x"]
    host.revoke_permissions("third.party")
    assert not host.pump_claimed_event("third.party", event)
    assert host.automation_snapshot()[0]["authorized_events"] == []


def test_trigger_ack_rechecks_topic_grant_and_generation(tmp_path, monkeypatch):
    database = MemeDB(tmp_path / "db.sqlite")
    host = _host(
        Config(tmp_path / "config.json", tmp_path / "data"),
        Mock(),
        lambda: None,
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
    )
    descriptor = {"permissions": {"events": ["x"]}, "actions": []}
    monkeypatch.setattr(
        host, "descriptor", lambda _: ({"active": "rev"}, tmp_path, descriptor)
    )
    monkeypatch.setattr(
        host,
        "list_plugins",
        lambda: [{"id": "third.party", "can_use": True, "descriptor": descriptor}],
    )
    store = EventStore(database, host.event_subscribers, eligible=lambda *_: True)
    host.bind_event_store(store)
    host.bind_confirm_permissions(lambda *_: True)
    host.permissions.authorize("third.party", "rev", descriptor)
    with database.write_unit() as conn:
        event_id = store.append(
            conn, "op", "x", {}, recipients=["third.party"], held=False
        )
    event = store.claim("third.party")
    assert not host.ack_trigger_event("third.party", event_id, "stale", 0)
    assert not host.ack_trigger_event("third.party", event_id, event["token"], 1)
    host.revoke_permissions("third.party")
    assert not host.ack_trigger_event("third.party", event_id, event["token"], 0)
    host.permissions.authorize("third.party", "rev", descriptor)
    assert host.ack_trigger_event("third.party", event_id, event["token"], 0)
    database.close()


def test_coordinator_pin_survives_pruning():
    coordinator = OperationCoordinator()
    first = "plugin:fixture:run:00000000-0000-0000-0000-000000000001"
    second = "plugin:fixture:run:00000000-0000-0000-0000-000000000002"
    coordinator.start(first, lambda _: None, pin=True)
    coordinator.wait(first, 5)
    coordinator.start(second, lambda _: None)
    coordinator.wait(second, 5)
    assert first not in coordinator.prune_plugin_records(retain=0)
    assert coordinator.settled_state(first) == "completed"
    coordinator.unpin(first)
    assert first in coordinator.prune_plugin_records(retain=0)
    coordinator.shutdown()


def test_retention_is_per_plugin():
    coordinator = OperationCoordinator()
    keys = []
    for plugin in ("one", "two"):
        for number in range(2):
            key = f"plugin:{plugin}:run:00000000-0000-0000-0000-{number:012d}"
            coordinator.start(key, lambda _: None)
            coordinator.wait(key, 5)
            keys.append(key)
    removed = coordinator.prune_plugin_records(retain=1)
    assert set(removed) == {keys[0], keys[2]}
    assert coordinator.query(keys[1]) is not None
    assert coordinator.query(keys[3]) is not None
    coordinator.shutdown()
