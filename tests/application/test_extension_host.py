import io
import json
import threading
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from ohmymeme_plugin_sdk import PluginContext, Registrar

from ohmymeme.app.extension_host import ExtensionHost
from ohmymeme.app.operation_coordinator import OperationCoordinator
from ohmymeme.core.assets import AssetPaths
from ohmymeme.core.config import Config
from ohmymeme.core.database import MemeDB
from ohmymeme.core.imports import HostImportSink, ImageImportService
from ohmymeme.core.manifest import build


def descriptor():
    # 合成此前未知来源，不借用任何官方 provider 或设置字段。
    empty = {"type": "object", "properties": {}, "additionalProperties": False}
    return {
        "schema_version": 2,
        "id": "future.unlisted",
        "version": "1.0.0",
        "display_name": "未预置的图片来源",
        "engines": {"host_api": {"min": 2, "max_exclusive": 3}},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v2",
                "name": "future.unlisted",
                "value": "future_source:create_plugin",
            },
            "payloads": [{"tag": "py3-none-any", "root": "payload"}],
        },
        "settings": {"version": 1, "schema": empty},
        "actions": [
            {
                "id": "submit",
                "execution": "task",
                "input_schema": empty,
                "result_schema": {"type": "object"},
                "uses": ["library.import@1"],
                "task": {
                    "cancellable": True,
                    "concurrency": "single",
                    "resources": ["library.write"],
                },
            },
            {
                "id": "inspect",
                "execution": "request",
                "input_schema": empty,
                "result_schema": {"type": "string"},
                "uses": [],
            },
        ],
        "contributes": [],
        "services": [],
        "resources": [],
        "migrations": [],
    }


class Executor:
    # 假运输仍经过真实 SDK 注册、Host 回调、SQLite、缓存和 manifest。
    def __init__(self, image):
        self.host = None
        self.image = image
        self.starts = []

    def start(self, plugin_id, root, declaration, generation, register_process=None):
        # 不启动进程；模拟 worker 内声明匹配后的冻结注册表。
        self.starts.append((plugin_id, generation))
        registrar = Registrar(declaration["actions"])

        def submit(context, arguments):
            # 插件仅写自己的临时输出，以相对路径申请公共导入。
            scope = self.host._tasks[context.task_id]
            output = scope.workspace / "out" / "image.png"
            output.parent.mkdir()
            output.write_bytes(self.image)
            return context.call(
                "library.import@1",
                "import_batch",
                {"items": [{"path": "out/image.png", "original_name": "image.png"}]},
            )

        registrar.action("submit", submit)
        registrar.action("inspect", lambda context, arguments: "ready")
        registrar.freeze()
        owner = self

        class Handle:
            # 同一传输接口同时支持动作与取消。
            def call(self, method, params, timeout=None):
                if method == "task.cancel":
                    return {"ok": True}

                def callback(service, name, arguments, timeout=None):
                    # 回调通道身份在外层绑定，不从插件参数获取。
                    return owner.host.worker_call(
                        plugin_id,
                        "callback.call",
                        {
                            "task_id": params["task_id"],
                            "service": service,
                            "method": name,
                            "arguments": arguments,
                        },
                    )

                context = PluginContext(
                    params["task_id"],
                    callback,
                    uses=next(
                        action
                        for action in declaration["actions"]
                        if action["id"] == params["action"]
                    )["uses"],
                )
                return registrar.dispatch(
                    params["action"], context, params["arguments"]
                )

        class Lease:
            # 假进程租约幂等释放，仍由真实协调器管理登记和清理。
            done = False

            def poll(self):
                return 0 if self.done else None

            def release(self):
                self.done = True

            terminate = release
            kill = release

            def wait(self, timeout=None):
                return 0

        if register_process is not None:
            register_process(Lease())
        return Handle()

    def stop(self, plugin_id):
        # 假运输无进程资源。
        pass

    def shutdown(self):
        # 假运输的关闭不代替协调器真实排空。
        pass


class Runtime:
    # 状态查询只解析本地资格，不运行插件。
    def resolve_descriptor(self, declaration, root):
        return {"payload": str(root / "payload")}


@pytest.fixture
def host(tmp_path):
    # 所有文件和数据库均属于 pytest 临时目录。
    config = Config(tmp_path / "config.json", tmp_path / "data")
    database = MemeDB(config.db_path)
    assets = AssetPaths(config.data_dir, config.cache_dir)
    coordinator = OperationCoordinator()
    image = io.BytesIO()
    Image.new("RGB", (2, 2), "blue").save(image, "PNG")
    executor = Executor(image.getvalue())
    value = ExtensionHost(
        config,
        coordinator,
        lambda: HostImportSink(
            ImageImportService(database, assets, lambda: build(database, assets))
        ),
        executor,
        Runtime(),
    )
    executor.host = value
    package = tmp_path / "unknown.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("plugin.json", json.dumps(descriptor()))
        archive.writestr("payload/future_source.py", "# plugin implementation\n")
    value.install_zip(package)
    yield value, database, assets
    coordinator.shutdown()
    value.shutdown()
    database.close()


def test_unknown_plugin_reaches_real_library_commit(host):
    # 未知来源通过相同平台真实提交，不新增 Enum、Bridge 或根字段。
    value, database, assets = host
    assert value.status("future.unlisted")["can_use"]
    assert value.executor.starts == []
    ref = value.start_task("future.unlisted", "submit", {})
    value.coordinator.wait(ref["task_id"], 5)
    result = value.get_task(ref["task_id"])
    assert result["state"] == "completed" and result["error"] is None
    row = database.get_by_id(result["result"]["imported_ids"][0])
    assert assets.resolve(row["filename"], row["rel_path"]).is_file()
    assert (
        json.loads(assets.manifest_path.read_text())["memes"][0]["filename"]
        == row["filename"]
    )
    assert value.status("future.unlisted")["runtime_health"] == "ready"
    assert not value._tasks[ref["task_id"]].workspace.exists()


def test_requests_use_declared_action_and_reject_unknown_before_execution(host):
    # request/task 执行方式不可互换，也不执行任意名称。
    value, _, _ = host
    with pytest.raises(ValueError, match="action_not_declared"):
        value.invoke("future.unlisted", "arbitrary", {})
    with pytest.raises(ValueError, match="action_execution_mismatch"):
        value.invoke("future.unlisted", "submit", {})
    assert not value.executor.starts
    assert value.invoke("future.unlisted", "inspect", {}) == "ready"


def test_cancel_before_worker_start_never_activates_plugin(host, monkeypatch):
    # 已准入但尚未启动的任务仍属于取消/变更清单。
    value, database, _ = host
    entered, release = threading.Event(), threading.Event()
    run = value._run

    def delayed(scope, context):
        # 在真正准备 workspace/worker 前暂停。
        entered.set()
        assert release.wait(5)
        run(scope, context)

    monkeypatch.setattr(value, "_run", delayed)
    ref = value.start_task("future.unlisted", "submit", {})
    try:
        assert entered.wait(5)
        assert value.cancel_task(ref["task_id"])["cancel_requested"]
    finally:
        release.set()
        value.coordinator.wait(ref["task_id"], 5)
    assert value.get_task(ref["task_id"])["state"] == "cancelled"
    assert not value.executor.starts
    assert not database.search()


def test_uninstall_preserves_plugin_data_and_ends_admission(host):
    # 卸载实现不清除配置，也不能继续发起旧动作。
    value, _, _ = host
    value.settings.write("future.unlisted", descriptor()["settings"]["schema"], {})
    value.uninstall("future.unlisted")
    assert (
        Path(value.config.data_dir) / "plugin-data/future.unlisted/settings.json"
    ).is_file()
    assert not value.status("future.unlisted")["can_use"]
    with pytest.raises(ValueError):
        value.start_task("future.unlisted", "submit", {})


def test_cancelled_startup_does_not_quarantine_environment(host, monkeypatch):
    # 启动取消导致运输失败属于取消，不把同一版本永久误判为坏环境。
    value, _, _ = host

    def cancelled_start(*args, **kwargs):
        # 模拟协调器已发取消后启动握手被关闭。
        key = next(iter(value._tasks))
        value.coordinator.cancel(key)
        raise RuntimeError("worker closed during cancellation")

    monkeypatch.setattr(value.executor, "start", cancelled_start)
    ref = value.start_task("future.unlisted", "submit", {})
    value.coordinator.wait(ref["task_id"], 5)
    assert value.get_task(ref["task_id"])["state"] == "cancelled"
    assert value.get_task(ref["task_id"])["error"] is None
    assert value.status("future.unlisted")["can_use"]


def test_completed_worker_does_not_delete_workspace_during_callback(host, monkeypatch):
    # 即使 worker 提前结束，尚未退出的宿主回调仍保有工作目录。
    value, _, _ = host
    entered, release, worker_returned = (threading.Event() for _ in range(3))
    callback_threads = []

    def dispatch(*args):
        # 模拟真实导入事务正在读取 staging，禁止并发删除。
        entered.set()
        assert release.wait(5)
        assert args[2].workspace.is_dir()
        return {"imported_ids": [], "rejected": 0}

    def start(plugin_id, root, declaration, generation, register_process=None):
        class Handle:
            def call(self, method, params, timeout=None):
                # 故意让运输先返回而回调线程尚未结束。
                thread = threading.Thread(
                    target=value.worker_call,
                    args=(
                        plugin_id,
                        "callback.call",
                        {
                            "task_id": params["task_id"],
                            "service": "library.import@1",
                            "method": "import_batch",
                            "arguments": {"items": []},
                        },
                    ),
                )
                callback_threads.append(thread)
                thread.start()
                assert entered.wait(5)
                worker_returned.set()
                return {"imported_ids": [], "rejected": 0}

        return Handle()

    monkeypatch.setattr(value.services, "dispatch", dispatch)
    monkeypatch.setattr(value.executor, "start", start)
    task = value.start_task("future.unlisted", "submit", {})
    try:
        assert worker_returned.wait(5)
        scope = value._tasks[task["task_id"]]
        assert scope.active and scope.workspace.is_dir()
        assert value.get_task(task["task_id"])["state"] == "running"
    finally:
        release.set()
        value.coordinator.wait(task["task_id"], 5)
        for thread in callback_threads:
            thread.join(5)
    assert value.get_task(task["task_id"])["state"] == "completed"
    assert not scope.workspace.exists()


def test_enable_intent_does_not_change_current_process(host):
    # 开关只持久化意图，本次进程的可用性保持启动快照。
    value, _, _ = host
    state = value.set_enabled("future.unlisted", False)
    assert state["can_use"] and state["pending_restart"]
    assert not state["configured_enabled"] and state["effective_enabled"]
    with pytest.raises(ValueError, match="boolean"):
        value.set_enabled("future.unlisted", "false")


def test_legacy_archive_and_plugin_owned_migration(tmp_path):
    # 基础设置后续保存不会覆盖逐字节旧档，未知字段由插件映射消费。
    original = b'{"old_source_path":"fixture-path", "unrecognized": [1, 2]}\n'
    config_path = tmp_path / "config.json"
    config_path.write_bytes(original)
    config = Config(config_path, tmp_path / "data")
    coordinator = OperationCoordinator()
    value = ExtensionHost(config, coordinator, lambda: None, runtime=Runtime())
    declaration = descriptor()
    declaration["settings"]["schema"] = {
        "type": "object",
        "properties": {"path": {"type": "string", "default": ""}},
        "additionalProperties": False,
    }
    declaration["migrations"] = [
        {
            "id": "old-path",
            "from": "legacy-flat-config-v1",
            "rules": [{"source": "old_source_path", "target": "path", "secret": False}],
        }
    ]
    package = tmp_path / "migration.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("plugin.json", json.dumps(declaration))
    value.install_zip(package)
    assert value.migrate_settings("future.unlisted") == {"path": "fixture-path"}
    assert value.migrate_settings("future.unlisted") == {"path": "fixture-path"}
    config.set("hotkey", "ctrl+shift+y")
    config.save()
    restarted = ExtensionHost(config, coordinator, lambda: None)
    assert restarted.settings.has_legacy()
    archive = config.data_dir / "plugin-data/legacy/config.v1.json"
    assert archive.read_bytes() == original
    assert json.loads(archive.read_bytes())["unrecognized"] == [1, 2]
