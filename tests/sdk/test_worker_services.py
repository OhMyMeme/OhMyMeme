import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

SDK = Path(__file__).resolve().parents[2] / "packages/plugin-sdk/src"
sys.path.insert(0, str(SDK))

from ohmymeme_plugin_sdk import Registrar  # noqa: E402
from ohmymeme_plugin_sdk.rpc import RpcError  # noqa: E402
from ohmymeme_plugin_sdk.worker import PluginWorker, run  # noqa: E402


class FakeStore:
    # 只使用临时文件和内存事件，不创建 socket、网络连接或进程。
    def __init__(self, context, values):
        self.context = context
        self.values = values
        self.calls = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.close_entered = threading.Event()
        self.close_count = 0
        self.close_fail = False
        self.call_fail = False

    def connect(self):
        self.calls.append(("connect",))
        self.entered.set()
        assert self.release.wait(3)
        if self.call_fail:
            raise RuntimeError("must-not-echo-operation-secret")
        return True

    def test_connection(self):
        self.calls.append(("test_connection",))
        return False

    def clear_directory_cache(self):
        self.calls.append(("clear_directory_cache",))
        return None

    def upload_file(self, source, key):
        self.calls.append(("upload_file", source, key, source.read_bytes()))
        return False

    def download_file(self, key, target):
        self.calls.append(("download_file", key, target))
        assert target.parent.is_dir()
        target.write_bytes(b"download-fixture")
        return True

    def list_files(self, prefix):
        self.calls.append(("list_files", prefix))
        return [{"key": "../host-will-filter", "size": 17}, {"key": "safe"}]

    def ensure_remote_dir(self, prefix):
        self.calls.append(("ensure_remote_dir", prefix))
        return None

    def file_exists(self, key):
        self.calls.append(("file_exists", key))
        return False

    def delete_file(self, key):
        self.calls.append(("delete_file", key))
        return True

    def close(self):
        self.close_entered.set()
        self.close_count += 1
        if self.close_fail:
            raise RuntimeError("close-secret")
        assert self.release.is_set()


@pytest.fixture
def prepared(tmp_path):
    # 使用真实 Registrar 与 worker 分派；仅替换服务工厂和 IPC 对端。
    service = {
        "id": "objects",
        "protocol": "object-store",
        "version": 1,
        "open_schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"connection": {"type": "integer"}},
        },
        "uses": ["fixture.callback@1"],
    }
    action = {
        "id": "echo",
        "execution": "task",
        "uses": [],
        "input_schema": {"type": "object"},
        "result_schema": {"type": "integer"},
        "task": {"cancellable": True, "concurrency": "single", "resources": []},
    }
    worker = PluginWorker("fixture.store", tmp_path, tmp_path, 7)
    worker._descriptor = {
        "services": [service],
        "actions": [action],
        "settings": {
            "version": 1,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "endpoint": {"type": "string", "default": "fixture"},
                    "token": {"type": "string", "x-secret": True},
                },
            },
        },
    }
    state = {"factory": None, "action": lambda _context, _values: 7}
    stores, callbacks, threads = [], [], []

    def factory(context, values):
        # 工厂可以模拟失败或阻塞，但不借宿主配置或第三方库。
        if state["factory"] is not None:
            return state["factory"](context, values)
        store = FakeStore(context, values)
        stores.append(store)
        return store

    worker._registrar = Registrar([action], [service])
    worker._registrar.action(
        "echo", lambda context, values: state["action"](context, values)
    )
    worker._registrar.service("objects", factory)
    worker._registrar.freeze()
    worker.channel = SimpleNamespace(
        call=lambda method, params, **kwargs: callbacks.append((method, params)) or {},
        notify=lambda *_args: None,
    )

    def opening(owner="owner-one", root=None, **values):
        # 默认参数对应冻结的 service.open 协议。
        return worker.handle_request(
            "service.open",
            {
                "service": "objects",
                "owner_task_id": owner,
                "workspace": str(root or tmp_path),
                "settings": {"token": "secret"},
                "arguments": values,
            },
        )["handle"]

    def calling(handle, method, values=None):
        # 不注入额外 workspace，文件参数只允许相对路径。
        return worker.handle_request(
            "service.call",
            {
                "handle": handle,
                "method": method,
                "arguments": values or {},
            },
        )

    def start(callback):
        # 捕获后台调用结果，测试用事件决定阻塞何时结束。
        outcomes = []

        def target():
            try:
                outcomes.append(callback())
            except BaseException as error:
                outcomes.append(error)

        thread = threading.Thread(target=target, daemon=True)
        threads.append(thread)
        thread.start()
        return thread, outcomes

    fixture = SimpleNamespace(
        worker=worker,
        stores=stores,
        state=state,
        callbacks=callbacks,
        open=opening,
        call=calling,
        start=start,
        root=tmp_path,
    )
    try:
        yield fixture
    finally:
        for store in stores:
            store.release.set()
            store.close_fail = False
        worker.shutdown()
        for thread in threads:
            thread.join(3)
            assert not thread.is_alive()
        assert worker.drained.wait(3), "fake sessions must remain reclaimable"
        worker._services.finish()


def test_open_factory_uses_declared_context_and_validated_settings(prepared):
    handle = prepared.open(connection=3)
    store = prepared.stores[0]
    assert store.values == {"connection": 3}
    assert dict(store.context.settings) == {"endpoint": "fixture", "token": "secret"}
    assert store.context.task_id == "owner-one"
    store.context.call("fixture.callback@1", "check", {"a": 1})
    assert prepared.callbacks[-1] == (
        "callback.call",
        {
            "task_id": "owner-one",
            "service": "fixture.callback@1",
            "method": "check",
            "arguments": {"a": 1},
        },
    )
    with pytest.raises(ValueError, match="not declared"):
        store.context.call("other@1", "check", {})
    with pytest.raises(TypeError):
        store.context.settings["endpoint"] = "mutated"
    assert isinstance(handle, str) and handle
    assert not prepared.worker.drained.is_set()
    assert prepared.worker._tasks == {}


@pytest.mark.parametrize(
    "method,values,result",
    [
        ("connect", {}, True),
        ("test_connection", {}, False),
        ("clear_directory_cache", {}, None),
        ("ensure_remote_dir", {"prefix": "/remote/memes/"}, None),
        ("file_exists", {"key": "remote/name"}, False),
        ("delete_file", {"key": "remote/name"}, True),
    ],
)
def test_fixed_simple_method_signatures(prepared, method, values, result):
    assert prepared.call(prepared.open(), method, values) is result
    expected = (method,) + tuple(values.values())
    assert prepared.stores[0].calls == [expected]


def test_file_calls_use_workspace_path_and_listing_is_not_filtered(prepared):
    source = prepared.root / "source"
    source.write_bytes(b"upload-fixture")
    handle = prepared.open()
    assert (
        prepared.call(handle, "upload_file", {"path": "source", "key": "/remote/a"})
        is False
    )
    assert prepared.stores[0].calls[-1] == (
        "upload_file",
        source.resolve(),
        "/remote/a",
        b"upload-fixture",
    )
    assert (
        prepared.call(
            handle, "download_file", {"key": "remote/b", "path": "nested/new/file"}
        )
        is True
    )
    assert (prepared.root / "nested/new/file").read_bytes() == b"download-fixture"
    result = prepared.call(handle, "list_files", {"prefix": "remote/"})
    assert result == [{"key": "../host-will-filter", "size": 17}, {"key": "safe"}]
    result[0]["size"] = 0
    assert prepared.call(handle, "list_files", {"prefix": "remote/"})[0]["size"] == 17


@pytest.mark.parametrize("method", ["private", "__class__", "close", [], None])
def test_unknown_methods_never_reflect_instance_attributes(prepared, method):
    with pytest.raises(RpcError, match="service_method_unknown"):
        prepared.call(prepared.open(), method)
    assert prepared.stores[0].calls == []


def test_unknown_handle_and_argument_shapes_are_rejected(prepared):
    with pytest.raises(RpcError, match="service_handle_unknown"):
        prepared.call("not-a-handle", "connect")
    handle = prepared.open()
    for method, values in [
        ("connect", {"unexpected": True}),
        ("list_files", {}),
        ("upload_file", {"path": "file"}),
        ("file_exists", {"key": 1}),
    ]:
        with pytest.raises(RpcError, match="invalid_service_arguments"):
            prepared.call(handle, method, values)
    with pytest.raises(RpcError, match="invalid_service_arguments"):
        prepared.worker.handle_request(
            "service.call",
            {
                "handle": handle,
                "method": "connect",
                "workspace": "other",
            },
        )
    assert prepared.stores[0].calls == []


@pytest.mark.parametrize(
    "relative",
    [
        "",
        "/absolute",
        "../outside",
        "a/../outside",
        "a//b",
        "a\\b",
        "C:/host/cache",
        ".",
        "a/.",
        "a\x00b",
        "a:b",
        "NUL",
        "con.png",
        "folder/COM1",
        "file.",
        "file ",
    ],
)
def test_invalid_file_paths_never_reach_backend(prepared, relative):
    handle = prepared.open()
    for method in ("upload_file", "download_file"):
        with pytest.raises(RpcError, match="path_invalid"):
            prepared.call(handle, method, {"key": "remote", "path": relative})
    assert prepared.stores[0].calls == []


def test_missing_source_directory_and_symlink_escape_are_rejected(
    prepared, monkeypatch
):
    handle = prepared.open()
    for relative in ("missing", "folder"):
        (prepared.root / "folder").mkdir(exist_ok=True)
        with pytest.raises(RpcError, match="path_invalid"):
            prepared.call(handle, "upload_file", {"key": "r", "path": relative})
    link = prepared.root / "escape"
    link.mkdir()
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == link or original(path))
    for method in ("upload_file", "download_file"):
        with pytest.raises(RpcError, match="path_invalid"):
            prepared.call(handle, method, {"key": "r", "path": "escape/secret"})
    assert not (link / "secret").exists()
    assert prepared.stores[0].calls == []


def test_service_schema_unknown_protocol_and_settings_fail_before_factory(prepared):
    params = {
        "service": "objects",
        "owner_task_id": "owner",
        "workspace": str(prepared.root),
        "settings": {},
        "arguments": {},
    }
    for patch in (
        {"arguments": {"connection": "bad"}},
        {"settings": {"unknown": 1}},
        {"settings": []},
    ):
        with pytest.raises(RpcError, match="invalid_service_arguments"):
            prepared.worker.handle_request("service.open", {**params, **patch})
    with pytest.raises(RpcError, match="service_unknown"):
        prepared.worker.handle_request("service.open", {**params, "service": "unknown"})
    prepared.worker._descriptor["services"][0]["protocol"] = "not-object-store"
    with pytest.raises(RpcError, match="service_protocol_unsupported"):
        prepared.worker.handle_request("service.open", params)
    assert prepared.stores == []
    assert prepared.worker.drained.is_set()


def test_same_owner_multiple_connections_but_no_cross_owner_or_workspace(prepared):
    first, second = prepared.open(), prepared.open(connection=2)
    assert first != second
    assert prepared.stores[0].context is not prepared.stores[1].context
    with pytest.raises(RpcError, match="owner_busy"):
        prepared.open(owner="owner-two")
    other = prepared.root / "other-workspace"
    other.mkdir()
    with pytest.raises(RpcError, match="owner_scope_mismatch"):
        prepared.open(root=other)
    assert prepared.worker.handle_request("service.close", {"handle": first}) == {
        "ok": True
    }
    assert prepared.call(second, "connect") is True
    prepared.worker.handle_request("service.close", {"handle": second})
    assert prepared.worker.drained.is_set()
    assert prepared.open(owner="owner-two")


def test_services_do_not_share_ordinary_action_busy_state(prepared):
    entered, release = threading.Event(), threading.Event()

    def action(_context, _values):
        entered.set()
        assert release.wait(3)
        return 7

    prepared.state["action"] = action
    thread, result = prepared.start(
        lambda: prepared.worker.invoke(
            {
                "action": "echo",
                "task_id": "owner-one",
                "workspace": str(prepared.root),
            }
        )
    )
    try:
        assert entered.wait(1)
        assert prepared.call(prepared.open(), "connect") is True
        with pytest.raises(RpcError, match="owner_busy"):
            prepared.open(owner="other-owner")
    finally:
        release.set()
        thread.join(3)
    assert result == [7]
    assert not prepared.worker.drained.is_set()


def test_different_sessions_call_in_parallel(prepared):
    first, second = prepared.open(), prepared.open()
    for store in prepared.stores:
        store.release.clear()
    threads = [
        prepared.start(lambda handle=handle: prepared.call(handle, "connect"))
        for handle in (first, second)
    ]
    try:
        assert all(store.entered.wait(1) for store in prepared.stores)
    finally:
        for store in prepared.stores:
            store.release.set()
        for thread, result in threads:
            thread.join(3)
            assert result == [True]


def test_cancel_notifies_all_owner_contexts_without_faking_drain(prepared):
    first, _second = prepared.open(), prepared.open()
    active = prepared.stores[0]
    active.release.clear()
    thread, result = prepared.start(lambda: prepared.call(first, "connect"))
    try:
        assert active.entered.wait(1)
        assert prepared.worker.cancel({"task_id": "owner-one"}) == {"cancelled": True}
        assert all(store.context.cancelled() for store in prepared.stores)
        assert not prepared.worker.drained.is_set()
        assert not active.close_entered.is_set()
        with pytest.raises(RpcError, match="task_cancelled"):
            prepared.open()
    finally:
        active.release.set()
        thread.join(3)
    assert len(result) == 1 and result[0].code == "task_cancelled"
    assert prepared.worker.drained.wait(2)
    assert all(store.close_count == 1 for store in prepared.stores)


def test_close_waits_for_same_session_call_and_keeps_sibling_usable(
    prepared, monkeypatch
):
    first, second = prepared.open(), prepared.open()
    store = prepared.stores[0]
    store.release.clear()
    caller, call_result = prepared.start(lambda: prepared.call(first, "connect"))
    assert store.entered.wait(1)
    cancelled = threading.Event()
    entry = prepared.worker._services._sessions[first]
    original = entry.event.set

    def mark_closing():
        original()
        cancelled.set()

    monkeypatch.setattr(entry.event, "set", mark_closing)
    closer, close_result = prepared.start(
        lambda: prepared.worker.handle_request("service.close", {"handle": first})
    )
    try:
        assert cancelled.wait(1)
        assert not store.close_entered.is_set()
    finally:
        store.release.set()
        caller.join(3)
        closer.join(3)
    assert call_result[0].code == "task_cancelled"
    assert close_result == [{"ok": True}]
    assert store.close_count == 1
    assert prepared.call(second, "connect") is True


def test_failed_factory_cancels_and_closes_existing_owner_sessions(prepared):
    prepared.open()

    def fail(_context, _values):
        raise RuntimeError("secret-must-not-leak")

    prepared.state["factory"] = fail
    with pytest.raises(RpcError, match="service_open_failed") as raised:
        prepared.open()
    assert "secret-must-not-leak" not in str(raised.value)
    assert prepared.worker.drained.wait(2)
    assert prepared.stores[0].context.cancelled()
    assert prepared.stores[0].close_count == 1


def test_cancel_during_open_reclaims_instance_before_returning_failure(prepared):
    entered, release = threading.Event(), threading.Event()
    contexts = []

    def delayed(context, values):
        contexts.append(context)
        entered.set()
        assert release.wait(3)
        instance = FakeStore(context, values)
        prepared.stores.append(instance)
        return instance

    prepared.state["factory"] = delayed
    thread, result = prepared.start(prepared.open)
    try:
        assert entered.wait(1)
        prepared.worker.cancel({"task_id": "owner-one"})
        assert contexts[0].cancelled()
        assert not prepared.worker.drained.is_set()
    finally:
        release.set()
        thread.join(3)
    assert result[0].code == "task_cancelled"
    assert prepared.worker.drained.wait(2)
    assert prepared.stores[0].close_count == 1


def test_failed_call_cancels_owner_and_does_not_echo_secrets(prepared):
    first, _second = prepared.open(), prepared.open()
    prepared.stores[0].call_fail = True
    with pytest.raises(RpcError, match="service_call_failed") as raised:
        prepared.call(first, "connect")
    assert "must-not-echo" not in str(raised.value)
    assert prepared.worker.drained.wait(2)
    assert all(
        store.context.cancelled() and store.close_count == 1
        for store in prepared.stores
    )


def test_non_json_backend_result_fails_and_reclaims_connection(prepared):
    handle = prepared.open()
    prepared.stores[0].list_files = lambda _prefix: [{"not-json": object()}]
    with pytest.raises(RpcError, match="service_call_failed"):
        prepared.call(handle, "list_files", {"prefix": "r/"})
    assert prepared.worker.drained.wait(2)
    assert prepared.stores[0].close_count == 1


def test_close_failure_retains_handle_for_retry_and_prevents_false_drain(prepared):
    handle = prepared.open()
    store = prepared.stores[0]
    store.close_fail = True
    with pytest.raises(RpcError, match="service_close_failed"):
        prepared.worker.handle_request("service.close", {"handle": handle})
    assert handle in prepared.worker._services._sessions
    assert not prepared.worker.drained.is_set()
    assert store.context.cancelled()
    store.close_fail = False
    assert prepared.worker.handle_request("service.close", {"handle": handle}) == {
        "ok": True
    }
    assert store.close_count == 2
    assert prepared.worker.drained.is_set()
    with pytest.raises(RpcError, match="service_handle_unknown"):
        prepared.call(handle, "connect")


def test_shutdown_replies_before_cleanup_and_rejects_new_sessions(prepared):
    prepared.open()
    assert prepared.worker.handle_request("runtime.shutdown", {}) == {"ok": True}
    assert prepared.stores[0].context.cancelled()
    assert prepared.stores[0].close_count == 0
    assert not prepared.worker.drained.is_set()
    with pytest.raises(RpcError, match="invalid_state"):
        prepared.open()
    # 主循环收到已发送的回复完成通知后才执行实际关闭。
    prepared.worker.shutdown()
    assert prepared.worker.drained.wait(2)
    assert prepared.stores[0].close_count == 1


def test_shutdown_waits_for_blocking_call_before_real_close(prepared):
    handle = prepared.open()
    store = prepared.stores[0]
    store.release.clear()
    thread, outcomes = prepared.start(lambda: prepared.call(handle, "connect"))
    try:
        assert store.entered.wait(1)
        assert prepared.worker.handle_request("runtime.shutdown", {}) == {"ok": True}
        assert store.context.cancelled()
        prepared.worker.shutdown()
        assert not prepared.worker.drained.is_set()
        assert not store.close_entered.is_set()
    finally:
        store.release.set()
        thread.join(3)
    assert outcomes[0].code == "task_cancelled"
    assert prepared.worker.drained.wait(2)
    assert store.close_count == 1


def test_action_failure_closes_sessions_of_same_owner(prepared):
    prepared.open()
    prepared.state["action"] = lambda _context, _values: "invalid-result-schema"
    with pytest.raises(RpcError, match="action_failed"):
        prepared.worker.invoke(
            {
                "task_id": "owner-one",
                "action": "echo",
                "workspace": str(prepared.root),
            }
        )
    assert prepared.worker.drained.wait(2)
    assert prepared.stores[0].context.cancelled()
    assert prepared.stores[0].close_count == 1


def test_service_admission_rechecks_action_owner_after_input_validation(
    prepared, monkeypatch
):
    from ohmymeme_plugin_sdk import object_store

    entered, release = threading.Event(), threading.Event()
    action_entered, action_release = threading.Event(), threading.Event()
    original = object_store.apply_defaults

    def validate(*args):
        entered.set()
        assert release.wait(3)
        return original(*args)

    def action(_context, _values):
        action_entered.set()
        assert action_release.wait(3)
        return 7

    monkeypatch.setattr(object_store, "apply_defaults", validate)
    prepared.state["action"] = action
    opener, opened = prepared.start(prepared.open)
    actor = None
    try:
        assert entered.wait(1)
        actor, _result = prepared.start(
            lambda: prepared.worker.invoke(
                {
                    "task_id": "different-owner",
                    "action": "echo",
                    "workspace": str(prepared.root),
                }
            )
        )
        assert action_entered.wait(1)
        release.set()
        opener.join(3)
        assert opened[0].code == "owner_busy"
        assert prepared.stores == []
    finally:
        release.set()
        action_release.set()
        opener.join(3)
        if actor:
            actor.join(3)


def test_main_lifecycle_keeps_action_dispatch_and_closes_sessions(
    prepared, monkeypatch
):
    order = []

    class FakeChannel:
        # 不启动真实读线程，显式模拟回复发送完成的通知。
        def __init__(self, _reader, _writer, **callbacks):
            self.callbacks = callbacks

        def start(self):
            prepared.open()
            assert (
                prepared.worker.invoke(
                    {
                        "task_id": "owner-one",
                        "action": "echo",
                        "workspace": str(prepared.root),
                    }
                )
                == 7
            )
            assert self.callbacks["on_request"]("runtime.shutdown", {}) == {"ok": True}
            order.append("shutdown-replied")
            self.callbacks["on_request_complete"]("runtime.shutdown")

        def close(self, _reason):
            assert prepared.stores[0].close_count == 1
            order.append("channel-closed")
            self.callbacks["on_close"]("closed")

    monkeypatch.setattr(
        "ohmymeme_plugin_sdk.worker.PluginWorker", lambda *args: prepared.worker
    )
    monkeypatch.setattr("ohmymeme_plugin_sdk.worker.RpcChannel", FakeChannel)
    args = SimpleNamespace(
        plugin_id="fixture.store",
        package_root=prepared.root,
        payload_root=prepared.root,
        generation=7,
    )
    assert run(args, object(), object()) == 0
    assert order == ["shutdown-replied", "channel-closed"]


@pytest.mark.parametrize("mode", ["eof", "failure"])
def test_main_channel_loss_and_failure_reclaim_sessions(prepared, monkeypatch, mode):
    class FakeChannel:
        # EOF 或循环异常都必须通过主循环 finally 排空实例。
        def __init__(self, _reader, _writer, **callbacks):
            self.callbacks = callbacks

        def start(self):
            prepared.open()
            if mode == "eof":
                self.callbacks["on_close"]("eof")
            else:
                raise RuntimeError("fixture-channel-failed")

        def close(self, _reason):
            assert prepared.stores[0].close_count == 1

    monkeypatch.setattr(
        "ohmymeme_plugin_sdk.worker.PluginWorker", lambda *args: prepared.worker
    )
    monkeypatch.setattr("ohmymeme_plugin_sdk.worker.RpcChannel", FakeChannel)
    args = SimpleNamespace(
        plugin_id="fixture.store",
        package_root=prepared.root,
        payload_root=prepared.root,
        generation=7,
    )
    if mode == "failure":
        with pytest.raises(RuntimeError, match="fixture-channel-failed"):
            run(args, object(), object())
    else:
        assert run(args, object(), object()) == 0
    assert prepared.stores[0].context.cancelled()
