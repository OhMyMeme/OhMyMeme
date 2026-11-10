import hashlib
import json
import threading
import zipfile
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
from ohmymeme.application.plugin.host import ExtensionHost
from ohmymeme.application.operations.coordinator import OperationCoordinator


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


@pytest.fixture
def host(tmp_path):
    # 合成未知对象存储，传输为 mock，不启动网络或进程。
    config = Config(tmp_path / "config.json", tmp_path / "data")
    coordinator = OperationCoordinator()
    runtime = SimpleNamespace(resolve_descriptor=lambda *_args: None)
    executor = Mock()
    leases = []

    def start(*args, register_process=None, grants=None, points=None, features=None):
        # 真实操作协调器持有可排空的假进程租约。
        assert grants == []
        assert isinstance(points, list)
        assert features == []
        lease = SimpleNamespace(done=False)
        lease.poll = lambda: 0 if lease.done else None
        lease.release = lambda: setattr(lease, "done", True)
        lease.terminate = lease.release
        lease.kill = lease.release
        lease.wait = lambda timeout=None: 0
        register_process(lease)
        leases.append(lease)
        handle = Mock()
        sequence = [0]

        def call(method, params, timeout=None):
            # 仅实现公共会话帧，未知行为直接拒绝。
            if method == "service.open":
                sequence[0] += 1
                return {"handle": "session-%d" % sequence[0]}
            if method in ("service.close", "task.cancel"):
                return {"ok": True}
            if method == "service.call":
                return True
            raise AssertionError(method)

        handle.call.side_effect = call
        return handle

    executor.start.side_effect = start
    value = _host(
        config,
        coordinator,
        lambda: None,
        executor,
        runtime,
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
    )
    value.bind_confirm_permissions(lambda *_: True)
    descriptor = {
        "schema_version": 3,
        "id": "future.store",
        "version": "1.0.0",
        "display_name": "未预置对象存储",
        "engines": {"host_api": ">=3.0,<4"},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
                "name": "future.store",
                "value": "future_store:create_plugin",
            },
            "payloads": [{"tag": "py3-none-any", "root": "payload"}],
        },
        "actions": [],
        "services": [
            {
                "id": "objects",
                "protocol": "object-store",
                "version": 1,
                "open_schema": {"type": "object", "additionalProperties": False},
                "uses": [],
            }
        ],
    }
    archive = tmp_path / "store.zip"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("plugin.json", json.dumps(descriptor))
        source = b"# synthetic service; execution is supplied by the transport stub\n"
        package.writestr("payload/site-packages/future_store.py", source)
        package.writestr(
            "payload/inventory.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "files": {
                        "site-packages/future_store.py": hashlib.sha256(
                            source
                        ).hexdigest()
                    },
                }
            ),
        )
    value.install_zip(archive)
    yield value, leases
    coordinator.shutdown()
    value.shutdown()


def run_operation(host, work):
    # 服务 scope 挂在实际准入的公共任务上，不另造任务状态机。
    errors = []

    def worker(context):
        try:
            work(context)
        except Exception as error:
            errors.append(error)

    host.coordinator.start("sync.push", worker)
    host.coordinator.wait("sync.push", 5)
    if errors:
        raise errors[0]


def test_multiple_connections_share_one_worker_but_have_independent_handles(host):
    # 同一同步操作可创建独立传输连接，不重复取得单 worker 进程租约。
    value, leases = host
    workspaces = []

    def work(context):
        with value.service_owner("future.store", "objects", context) as owner:
            first, second = owner.open(), owner.open()
            assert first.handle != second.handle
            assert first.workspace == second.workspace
            workspaces.append(first.workspace)
            assert first.call("connect") is True
            first.close()
            assert not leases[0].done
            assert second.call("connect") is True

    run_operation(value, work)
    assert value.executor.start.call_count == 1
    assert leases[0].done
    assert not workspaces[0].exists()
    assert not value._service_owners


def test_invalid_open_and_missing_service_fail_without_leaking_owner(host):
    # schema 和服务身份都由声明决定；错误不会遗留活动版本门禁。
    value, leases = host

    def work(context):
        with pytest.raises(ValueError, match="service_not_declared"):
            value.service_owner("future.store", "unknown", context)
        with value.service_owner("future.store", "objects", context) as owner:
            with pytest.raises(ValueError):
                owner.open([])

    run_operation(value, work)
    assert all(lease.done for lease in leases)
    assert not value._service_owners


def test_change_requests_owner_cancel_and_waits_for_real_close(host):
    # 取消响应不等于排空，卸载门禁等实际会话和操作退出。
    value, leases = host
    active, finish = threading.Event(), threading.Event()
    saved = []

    def worker(context):
        with value.service_owner("future.store", "objects", context) as owner:
            saved.append(owner)
            owner.open()
            active.set()
            assert finish.wait(5)

    value.coordinator.start("sync.push", worker)
    assert active.wait(5)
    changed = []

    def change():
        with value.change("future.store"):
            changed.append(True)

    thread = threading.Thread(target=change)
    thread.start()
    try:
        assert saved[0]._cancel.wait(5)
        assert not changed and not leases[0].done
    finally:
        finish.set()
        value.coordinator.wait("sync.push", 5)
        thread.join(5)
    assert changed == [True]
    assert leases[0].done and not value._service_owners


def test_remote_automatic_cleanup_does_not_mask_original_call_failure(host):
    # SDK 失败后可自动移除会话，后续 close 仍须幂等且保留原错误。
    value, leases = host

    def work(context):
        with value.service_owner("future.store", "objects", context) as owner:
            owner.open()
            transport = owner._handle.handle
            original = transport.call.side_effect

            def call(method, params, timeout=None):
                if method == "service.close":
                    error = RuntimeError("already drained")
                    error.code = "service_handle_unknown"
                    raise error
                return original(method, params, timeout=timeout)

            transport.call.side_effect = call
            raise RuntimeError("original transport failure")

    with pytest.raises(RuntimeError, match="original transport failure"):
        run_operation(value, work)
    assert leases[0].done and not value._service_owners


def test_owner_release_failure_preserves_scope_for_retry(host):
    # 租约释放失败时保持版本门禁，成功重试后才移除 owner。
    value, leases = host

    def work(context):
        owner = value.service_owner("future.store", "objects", context)
        original = leases[0].release
        attempts = []

        def release():
            attempts.append(True)
            if len(attempts) == 1:
                raise RuntimeError("release failed")
            original()

        leases[0].release = release
        with pytest.raises(RuntimeError, match="release failed"):
            owner.close()
        assert owner.scope.active
        assert owner.scope.workspace.exists()
        with pytest.raises(ValueError, match="plugin_busy"):
            value.service_owner("future.store", "objects", context)
        owner.close()
        assert not owner.scope.active
        assert not owner.scope.workspace.exists()

    run_operation(value, work)
    assert leases[0].done


def test_registered_cleanup_closes_forgotten_owner(host):
    value, leases = host
    owners = []

    def work(context):
        owners.append(value.service_owner("future.store", "objects", context))

    run_operation(value, work)
    assert leases[0].done
    assert not owners[0].scope.workspace.exists()
    assert not owners[0].scope.active
