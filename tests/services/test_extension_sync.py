import hashlib
import json
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.app.operation_coordinator import OperationCoordinator
from ohmymeme.app.pull_commit_service import PullCommitError
from ohmymeme.app.remote_mutation_coordinator import RemoteMutationCoordinator
from ohmymeme.app.remote_mutation_errors import RemoteMutationBusyError
from ohmymeme.core.domain import TaskKind, TaskState
from ohmymeme.application.sync import planning, service
from ohmymeme.application.sync.backends import (
    ObjectStoreBackend,
    SyncError,
    connection,
    get_backend,
)


# 清单 fixture 使用真实哈希，但不导入图片、数据库或插件。
def manifest(files):
    return {
        "version": 4,
        "memes": [
            {
                "filename": name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "file_size": len(data),
                "sort_order": index,
                "dir": "",
            }
            for index, (name, data) in enumerate(files.items())
        ],
        "collections": [],
    }


class FakeSession:
    # 假会话只读写临时字节，不创建 socket 或进程。
    def __init__(self, owner):
        self.owner = owner
        self.closed = False
        self.calls = []

    # 记录真实算法传入的字典协议与线程上下文。
    def call(self, method, arguments=None, timeout=60):
        assert not self.closed
        arguments = arguments or {}
        host = self.owner.host
        runtime = service._runtime()
        self.calls.append((method, arguments, timeout))
        host.calls.append((self, method, arguments, runtime))
        if host.on_call is not None:
            override = host.on_call(self, method, arguments)
            if override is not NotImplemented:
                return override
        if method == "upload_file":
            if host.barrier is not None and arguments["key"].startswith("/memes/"):
                host.barrier.wait(timeout=3)
            staged = self.owner.scope.workspace / arguments["path"]
            data = staged.read_bytes()
            host.staged.append((arguments["path"], data))
            with host.lock:
                host.remote[arguments["key"]] = data
            return True
        if method == "download_file":
            with host.lock:
                data = host.remote.get(arguments["key"])
            if data is None:
                return False
            (self.owner.scope.workspace / arguments["path"]).write_bytes(data)
            return True
        if method == "file_exists":
            return arguments["key"] in host.remote
        if method == "delete_file":
            with host.lock:
                return host.remote.pop(arguments["key"], None) is not None
        if method == "list_files":
            prefix = arguments["prefix"].rstrip("/") + "/"
            return [key[len(prefix) :] for key in host.remote if key.startswith(prefix)]
        assert method in (
            "connect",
            "test_connection",
            "clear_directory_cache",
            "ensure_remote_dir",
        )
        return True

    # owner 关闭会排空所有假会话。
    def close(self):
        self.closed = True


class FakeOwner:
    # 假进程租约真实登记到 OperationContext，但没有 OS 进程。
    def __init__(self, host, operation):
        self.host = host
        self.operation = operation
        self.sessions = []
        self.closed = False
        workspace = host.directory / ("owner-%d" % len(host.owners))
        workspace.mkdir()
        self.scope = SimpleNamespace(workspace=workspace)
        self.lease = Mock()
        self.lease.poll.return_value = None
        self.lease.release.side_effect = lambda: setattr(
            self.lease.poll, "return_value", 0
        )
        operation.register_process(self.lease)
        operation.register_temp(self.lease.release)
        operation.register_temp(lambda: shutil.rmtree(workspace, ignore_errors=True))

    # 单 owner 内每次 open 都返回独立连接。
    def open(self, arguments=None):
        assert arguments == {"opaque": "value"}
        session = FakeSession(self)
        self.sessions.append(session)
        return session

    # 资源清理顺序由测试检查，不调用任何真实进程接口。
    def close(self):
        for session in self.sessions:
            session.close()
        self.lease.release()
        shutil.rmtree(self.scope.workspace, ignore_errors=True)
        self.closed = True

    # 模拟公共 owner context。
    def __enter__(self):
        return self

    # 异常路径也必须结束 owner。
    def __exit__(self, *_args):
        self.close()


class FakeHost:
    # 任意新插件/服务 ID，不提供 SDK1 或专用配置接口。
    def __init__(self, directory):
        self.directory = directory
        self.coordinator = OperationCoordinator()
        self.owners = []
        self.references = []
        self.calls = []
        self.staged = []
        self.remote = {}
        self.on_call = None
        self.barrier = None
        self.lock = threading.Lock()

    # 每个网络操作建立一个 owner；传输线程不得再向协调器准入。
    def resolve_connection(self):
        # 未配置的合成测试没有可迁移旧档，不回退其他服务。
        return {}

    # 每个网络操作建立一个 owner；传输线程不得再向协调器准入。
    def service_owner(self, plugin_id, service_id, operation):
        self.references.append((plugin_id, service_id))
        assert (plugin_id, service_id) == ("unknown.vendor", "arbitrary.store")
        owner = FakeOwner(self, operation)
        self.owners.append(owner)
        return owner


@pytest.fixture
# 算法使用真实协调器，文件/连接/数据库均为独立临时 fixture 或 mock。
def harness(tmp_path, monkeypatch):
    data = tmp_path / "host-data"
    cache = data / "persistent-cache"
    cache.mkdir(parents=True)
    values = {
        "sync_connection": {
            "plugin_id": "unknown.vendor",
            "service_id": "arbitrary.store",
            "arguments": {"opaque": "value"},
        },
        "sync_threads": 2,
    }
    cfg = SimpleNamespace(data_dir=data, cache_dir=cache, get=values.get)
    db = Mock()
    db.get_all.return_value = []
    db.get_by_filename.return_value = None

    # manifest 发布只写本 fixture 的 JSON。
    def write(document):
        (data / service.REMOTE_INDEX).write_text(json.dumps(document), encoding="utf-8")

    write(manifest({}))
    mutations = RemoteMutationCoordinator(data)
    host = FakeHost(data)
    sync = service.SyncService(cfg, db, Mock(), write, mutations)
    sync.bind_extensions(host)
    for module, name in (
        (service, "get_config"),
        (service, "get_db"),
        (service, "load_manifest"),
        (planning, "get_config"),
    ):
        monkeypatch.setattr(
            module, name, Mock(side_effect=AssertionError("global fallback"))
        )
    yield SimpleNamespace(
        sync=sync,
        cfg=cfg,
        values=values,
        host=host,
        db=db,
        mutations=mutations,
        write=write,
    )
    host.coordinator.shutdown(timeout=2, child_grace=0)
    mutations.close()


# 写入本地数据与清单，不执行图片导入或数据库算法。
def local_files(harness, files):
    for name, data in files.items():
        (harness.cfg.cache_dir / name).write_bytes(data)
    harness.write(manifest(files))


# 每轮结束后等待线程、会话、假进程和 workspace 全部排空。
def assert_drained(harness):
    host = harness.host
    assert all(owner.closed for owner in host.owners)
    for owner in host.owners:
        assert not owner.scope.workspace.exists()
        assert all(session.closed for session in owner.sessions)
        key = owner.operation._record.kind
        snapshot = host.coordinator.query(key)
        assert not snapshot.inventory.threads
        assert not snapshot.inventory.processes
        assert not snapshot.inventory.temporary
        assert snapshot.inventory.database_leases == 0
        assert snapshot.inventory.config_leases == 0


# 真正 push 算法并发调用两个独立连接，共享一次 operation/owner。
def test_push_unknown_service_concurrency_and_context(harness):
    files = {"one.png": b"first", "two.png": b"second"}
    local_files(harness, files)
    harness.host.barrier = threading.Barrier(2)
    result = harness.sync.push()
    assert result["uploaded"] == 2
    assert result["errors"] == 0
    assert len(harness.host.owners) == 1
    owner = harness.host.owners[0]
    assert len(owner.sessions) == 3
    for session in owner.sessions:
        assert [call[0] for call in session.calls[:2]] == [
            "connect",
            "clear_directory_cache",
        ]
    for _session, _method, arguments, runtime in harness.host.calls:
        assert runtime.operation is owner.operation
        assert runtime.lease is not None
        if "path" in arguments:
            assert not Path(arguments["path"]).is_absolute()
            assert str(harness.cfg.cache_dir) not in json.dumps(arguments)
    names = [path for path, _data in harness.host.staged]
    assert len(set(names)) == len(names)
    assert harness.host.remote["/memes/one.png"] == files["one.png"]
    published = json.loads(harness.host.remote["/" + service.REMOTE_INDEX])
    assert {entry["filename"] for entry in published["memes"]} == set(files)
    assert harness.mutations.generation == 1
    assert harness.sync.get_sync_progress()["status"] == "done"
    assert_drained(harness)


# 相同哈希必须复核远端存在；存在则保留跳过与清单语义。
def test_push_unchanged_file_skips_only_confirmed_remote(harness):
    local_files(harness, {"one.png": b"same"})
    harness.host.remote["/memes/one.png"] = b"same"
    harness.host.remote["/" + service.REMOTE_INDEX] = json.dumps(
        manifest({"one.png": b"same"})
    ).encode()
    result = harness.sync.push()
    assert result["skipped"] == 1
    assert result["uploaded"] == 0
    assert not any(
        method == "upload_file" and arguments["key"].startswith("/memes/")
        for _session, method, arguments, _runtime in harness.host.calls
    )
    assert_drained(harness)


# 远端畸形结果中止 push，不发布新索引，失败记录和资源都真实收口。
def test_push_failure_does_not_publish_or_commit(harness, monkeypatch):
    local_files(harness, {"one.png": b"one"})
    hook = Mock()
    monkeypatch.setattr(threading, "excepthook", hook)

    # 回应不能被解释为上传成功。
    def on_call(_session, method, arguments):
        if method == "upload_file" and arguments["key"].startswith("/memes/"):
            return "not a boolean"
        return NotImplemented

    harness.host.on_call = on_call
    with pytest.raises(SyncError, match="上传失败"):
        harness.sync.push()
    assert "/" + service.REMOTE_INDEX not in harness.host.remote
    assert harness.mutations.generation == 0
    assert harness.sync.get_sync_progress()["status"] == "error"
    key = harness.host.owners[0].operation._record.kind
    assert harness.host.coordinator.query(key).state is TaskState.FAILED
    assert hook.call_count == 1
    assert_drained(harness)


# 写操作仍服从既有 mutation 忙碌错误，不创建游离的 owner。
def test_existing_mutation_blocks_write(harness, monkeypatch):
    monkeypatch.setattr(threading, "excepthook", Mock())
    with harness.mutations.mutation("local.writer"):
        with pytest.raises(RemoteMutationBusyError):
            harness.sync.upload_index()
    assert not harness.host.owners
    assert harness.mutations.generation == 0


# 未配置或未绑定不能使用旧字段、全局配置或当前宿主解释器作为后端。
def test_selection_and_binding_fail_closed(harness):
    harness.values.pop("sync_connection")
    assert "未配置" in harness.sync.sync_test()
    assert not harness.host.owners
    harness.values["sync_connection"] = {
        "plugin_id": "unknown.vendor",
        "service_id": "arbitrary.store",
        "arguments": {"opaque": "value"},
    }
    harness.sync.bind_extensions(None)
    assert "未绑定" in harness.sync.sync_test()
    with pytest.raises(SyncError, match="未绑定"):
        get_backend(harness.cfg)


@pytest.mark.parametrize(
    "value",
    [
        {"plugin_id": "anything"},
        "unknown",
        {"plugin_id": "", "service_id": "x", "arguments": {}},
    ],
)
# 连接是固定结构的不透明引用，无法按旧 sync_type 推导 provider。
def test_connection_reference_shape(value):
    with pytest.raises(SyncError, match="配置无效"):
        connection({"sync_connection": value})


@pytest.mark.parametrize(
    "method", ["download_index", "sync_test", "cleanup_remote_orphans"]
)
# 远端只读有真实资源记录，但不申请图库写 mutation。
def test_remote_readers_do_not_take_library_write_lease(harness, method):
    with harness.mutations.mutation("local.other-write"):
        result = getattr(harness.sync, method)()
    assert result in (None, "ok", {"ok": True, "orphans": [], "removed": 0})
    assert len(harness.host.owners) == 1
    assert harness.mutations.generation == 0
    assert len(harness.mutations.get_transcript()) == 2
    assert_drained(harness)


# 活动网络探测不阻止不相干本地只读任务，且进程/staging 已登记。
def test_reader_inventory_and_unrelated_local_task(harness):
    entered, release = threading.Event(), threading.Event()

    # 只阻塞假 RPC，便于主线程观察真实 coordinator 清单。
    def on_call(_session, method, _arguments):
        if method == "test_connection":
            entered.set()
            assert release.wait(3)
        return NotImplemented

    harness.host.on_call = on_call
    result = []
    thread = threading.Thread(target=lambda: result.append(harness.sync.sync_test()))
    thread.start()
    try:
        assert entered.wait(3)
        operation = harness.host.owners[0].operation
        snapshot = harness.host.coordinator.query(operation._record.kind)
        assert snapshot.inventory.processes
        assert snapshot.inventory.temporary
        assert snapshot.inventory.database_leases == 1
        assert snapshot.inventory.config_leases == 1
        assert "operation_busy" in harness.sync.sync_test()
        assert len(harness.host.owners) == 1
        local = threading.Event()
        harness.host.coordinator.start(TaskKind.CACHE_RESCAN, lambda _ctx: local.set())
        assert local.wait(2)
    finally:
        release.set()
        thread.join(3)
    assert result == ["ok"]
    assert_drained(harness)


# 所有索引和删除入口都消费相同 object-store 会话及写 lease。
def test_index_and_cleanup_mutations(harness):
    local_files(harness, {"one.png": b"one"})
    assert harness.sync.upload_index() is True
    assert harness.sync.download_index()["memes"][0]["filename"] == "one.png"
    harness.host.remote["/memes/one.png"] = b"one"
    harness.host.remote["/memes/orphan.png"] = b"orphan"
    assert harness.sync.cleanup_remote_orphans(True) == {
        "ok": True,
        "orphans": ["orphan.png"],
        "removed": 1,
    }
    assert harness.sync.delete_all_remote() == {"ok": True, "deleted": 1}
    assert harness.mutations.generation == 3
    assert len(harness.host.owners) == 4
    assert_drained(harness)


# pull 仍经既有提交服务，文件 staging 不把 journal/缓存目标传给插件。
def test_pull_keeps_commit_callbacks_and_operation_cancel_hook(harness, monkeypatch):
    remote = manifest({"remote.png": b"remote-image"})
    harness.host.remote["/" + service.REMOTE_INDEX] = json.dumps(remote).encode()
    harness.host.remote["/memes/remote.png"] = b"remote-image"
    received = []

    # 假 commit 仅验证接线，不执行 DB、真实图片解码或 journal 集成。
    class Commit:
        def __init__(self, assets, apply, write, build, matches, previous_location):
            # 接收既有回调，保留宿主持久提交的所有权。
            self.apply, self.write = apply, write
            assert assets.cache_dir == harness.cfg.cache_dir

        @staticmethod
        def metadata_matches(_database, _record):
            # 此 mock 不模拟数据库事务。
            return True

        def commit(self, projection, download, cancelled=None):
            # 此时真实 operation 未取消，下载仍须走窄 staging 适配器。
            assert cancelled is not None and not cancelled()
            destination = harness.cfg.cache_dir / "host-journal-staging"
            assert download(projection.memes[0], destination)
            received.append(destination.read_bytes())
            self.apply(projection)
            self.write(projection)
            return {"skipped": [], "cleanup_pending": False}

    monkeypatch.setattr(service, "PullCommitService", Commit)
    result = harness.sync.pull()
    assert result["downloaded"] == 1
    assert received == [b"remote-image"]
    harness.db.apply_remote_pull_metadata.assert_called_once()
    assert len(harness.host.owners) == 1
    assert harness.mutations.generation == 1
    assert_drained(harness)


# 协调器取消进入既有 pull commit 回调，保持 cancelled 结果且不 commit lease。
def test_pull_coordinator_cancellation_preserves_result(harness, monkeypatch):
    harness.host.remote["/" + service.REMOTE_INDEX] = json.dumps(manifest({})).encode()
    commit = Mock()

    # 在提交边界发起取消，不启动任何外部 worker。
    def cancelled(_projection, _download, cancelled=None):
        owner = harness.host.owners[0]
        harness.host.coordinator.cancel(owner.operation._record.kind)
        assert cancelled()
        raise PullCommitError("cancelled")

    commit.commit.side_effect = cancelled
    monkeypatch.setattr(service, "PullCommitService", Mock(return_value=commit))
    result = harness.sync.pull()
    assert result["cancelled"] is True
    assert harness.sync.get_sync_progress()["status"] == "cancelled"
    assert harness.mutations.generation == 0
    key = harness.host.owners[0].operation._record.kind
    assert harness.host.coordinator.query(key).state is TaskState.CANCELLED
    assert_drained(harness)


# 下载期间取消要清当前尚未进 journal 的 stage，再回到既有取消结果。
def test_pull_cancel_during_download_cleans_unjournaled_stage(harness, monkeypatch):
    remote = manifest({"remote.png": b"remote"})
    harness.host.remote["/" + service.REMOTE_INDEX] = json.dumps(remote).encode()
    stage = harness.cfg.cache_dir / ".pull-stage-current.tmp"
    commit = Mock()

    # 只在假插件的图片下载点取消，清单读取保持正常。
    def on_call(session, method, arguments):
        if method == "download_file" and arguments["key"].startswith("/memes/"):
            harness.host.coordinator.cancel(session.owner.operation._record.kind)
            raise RuntimeError("private plugin parameters")
        return NotImplemented

    # 这个 stage 尚未登记在提交服务的 entries/journal 中。
    def perform(projection, download, cancelled=None):
        stage.write_bytes(b"")
        with pytest.raises(PullCommitError, match="cancelled") as error:
            download(projection.memes[0], stage)
        assert not stage.exists()
        assert cancelled()
        raise error.value

    harness.host.on_call = on_call
    commit.commit.side_effect = perform
    monkeypatch.setattr(service, "PullCommitService", Mock(return_value=commit))
    assert harness.sync.pull()["cancelled"] is True
    assert harness.mutations.generation == 0
    assert_drained(harness)


# 原始异常参数不能进入公共结果、进度或日志。
def test_plugin_errors_never_escape_to_results_or_logs(harness, caplog):
    secret = "token=should-not-appear"

    # 伪造携带 secret 的任意插件错误。
    def on_call(_session, method, _arguments):
        if method == "test_connection":
            raise RuntimeError(secret)
        return NotImplemented

    harness.host.on_call = on_call
    result = harness.sync.sync_test()
    assert result != "ok"
    assert secret not in result + caplog.text + str(harness.sync.get_sync_progress())
    assert_drained(harness)


@pytest.fixture
# 适配器单测只需要一个普通 owner workspace 与 mock 会话。
def adapter_owner(tmp_path):
    workspace = tmp_path / "owner"
    workspace.mkdir()
    session = Mock()
    session.call.return_value = True
    owner = SimpleNamespace(
        scope=SimpleNamespace(workspace=workspace), open=Mock(return_value=session)
    )
    return owner, session


# 上传和下载都只传相对 staging，重复调用/多会话路径不冲突。
def test_adapter_unique_staging_and_file_projection(adapter_owner, tmp_path):
    owner, session = adapter_owner
    paths = []

    # 模拟插件只能在 owner workspace 内接收相对文件名。
    def call(method, arguments, timeout):
        if method in ("upload_file", "download_file"):
            relative = arguments["path"]
            paths.append(relative)
            assert not Path(relative).is_absolute()
            path = owner.scope.workspace / relative
            if method == "upload_file":
                assert path.read_bytes() == b"source"
            else:
                path.write_bytes(b"downloaded")
        return True

    session.call.side_effect = call
    source = tmp_path / "private-cache.png"
    source.write_bytes(b"source")
    first, second = ObjectStoreBackend(owner), ObjectStoreBackend(owner)
    assert first.upload_file(source, "/memes/a.png") is True
    assert first.upload_file(source, "/memes/a.png") is True
    assert second.download_file("/memes/b.png", tmp_path / "target") is True
    assert (tmp_path / "target").read_bytes() == b"downloaded"
    assert len(set(paths)) == 3
    assert not list(owner.scope.workspace.rglob("*.png"))
    first.close()
    first.close()
    second.close()
    assert not list(owner.scope.workspace.iterdir())


@pytest.mark.parametrize("value", [1, "yes", {}, None])
@pytest.mark.parametrize(
    "method", ["upload_file", "download_file", "file_exists", "delete_file"]
)
# 所有需要布尔结果的端口拒绝 truthy 或空值，不假装远端已提交。
def test_adapter_boolean_results_are_strict(adapter_owner, tmp_path, method, value):
    owner, session = adapter_owner
    session.call.return_value = value
    backend = ObjectStoreBackend(owner)
    local = tmp_path / "source"
    local.write_bytes(b"source")
    arguments = {
        "upload_file": (local, "/key"),
        "download_file": ("/key", local),
        "file_exists": ("/key",),
        "delete_file": ("/key",),
    }
    try:
        with pytest.raises(SyncError, match="返回类型无效"):
            getattr(backend, method)(*arguments[method])
    finally:
        backend.close()


# 危险 basename 和未知类型直接过滤，顶层未知结果拒绝。
def test_adapter_filters_untrusted_listing(adapter_owner):
    owner, session = adapter_owner
    backend = ObjectStoreBackend(owner)
    session.call.return_value = [
        "good.png",
        "../bad",
        "/absolute",
        ".hidden",
        "C:bad",
        "nul\x00name",
        None,
        {},
        3,
    ]
    assert backend.list_files("/memes") == ["good.png"]
    session.call.return_value = {"files": ["good.png"]}
    with pytest.raises(SyncError, match="list_files"):
        backend.list_files("/memes")
    backend.close()


# RPC 超时或关闭失败时不提前删 staging，也不靠 TemporaryDirectory finalizer 回收。
def test_adapter_retains_staging_until_session_drained(adapter_owner, tmp_path):
    owner, session = adapter_owner
    source = tmp_path / "source"
    source.write_bytes(b"source")
    backend = ObjectStoreBackend(owner)
    session.call.side_effect = TimeoutError("sensitive argument")
    with pytest.raises(SyncError, match="调用失败"):
        backend.upload_file(source, "/key")
    staged = list(owner.scope.workspace.rglob("*"))
    assert any(path.is_file() for path in staged)
    session.close.side_effect = TimeoutError("sensitive argument")
    with pytest.raises(SyncError, match="关闭失败"):
        backend.close()
    assert all(path.exists() for path in staged)
    session.close.side_effect = None
    backend.close()
    assert not list(owner.scope.workspace.iterdir())


# 算法 namespace 不消费配置中的任何底层字段。
def test_namespace_is_protocol_agnostic():
    cfg = Mock()
    cfg.get.side_effect = AssertionError("must not inspect config")
    assert planning._remote_root(cfg) == ""


# 模块兼容入口可注入明确假工厂，但不会自动发现具体 provider。
def test_backend_explicit_factory_only():
    fake = Mock()
    runtime = SimpleNamespace(backend_factory=lambda: fake)
    assert get_backend({}, runtime=runtime) is fake
    with pytest.raises(SyncError, match="未绑定"):
        get_backend({"sync_type": "arbitrary"})
