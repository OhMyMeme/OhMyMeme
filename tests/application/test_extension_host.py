import hashlib
import io
import json
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from ohmymeme_plugin_sdk import PluginContext, Registrar
from PIL import Image

from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.import_files import ImportFiles
from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.adapters.filesystem.manifest_store import ManifestFiles
from ohmymeme.adapters.filesystem.plugin_workspace import FilesystemPluginWorkspaces
from ohmymeme.adapters.media.import_decoder import ImportDecoder
from ohmymeme.adapters.plugins.github_source import GithubSource
from ohmymeme.adapters.plugins.isolated_runtime import payload_digest
from ohmymeme.adapters.plugins.package_store import PackageStore
from ohmymeme.adapters.plugins.path_grants import PathGrantStore
from ohmymeme.adapters.plugins.permissions import PermissionStore
from ohmymeme.adapters.plugins.service_files import PluginFiles
from ohmymeme.adapters.plugins.settings_store import PluginSettingsStore
from ohmymeme.adapters.plugins.storage import StorageService
from ohmymeme.adapters.sqlite.imports import ImportMetadata
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.imports.service import HostImportSink, ImageImportService
from ohmymeme.application.library.manifest import build
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.application.plugin.host import ExtensionHost
from ohmymeme.presentation.desktop.routes.extensions import register_extension_routes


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


def descriptor():
    # 合成此前未知来源，不借用任何官方 provider 或设置字段。
    empty = {"type": "object", "properties": {}, "additionalProperties": False}
    return {
        "schema_version": 3,
        "id": "future.unlisted",
        "version": "1.0.0",
        "display_name": "未预置的图片来源",
        "engines": {"host_api": ">=3.0,<4"},
        "permissions": {"library": ["write"], "background": {"tasks": 1}},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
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

    def start(
        self,
        plugin_id,
        root,
        declaration,
        generation,
        register_process=None,
        grants=None,
        points=None,
        features=None,
    ):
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
    from ohmymeme.application.library.transactions import LibraryWriteGate

    gate = LibraryWriteGate(config.data_dir)
    coordinator = OperationCoordinator()
    image = io.BytesIO()
    Image.new("RGB", (2, 2), "blue").save(image, "PNG")
    executor = Executor(image.getvalue())
    value = _host(
        config,
        coordinator,
        lambda: HostImportSink(
            ImageImportService(
                ImportMetadata(database, None),
                ImportFiles(assets),
                lambda: build(database, ManifestFiles(assets, atomic_json_write)),
                ImportDecoder(),
                mutation_coordinator=gate,
            )
        ),
        executor,
        Runtime(),
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
    )
    executor.host = value
    value.bind_confirm_permissions(lambda *_: True)
    package = tmp_path / "unknown.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("plugin.json", json.dumps(descriptor()))
        add_payload(archive)
    value.install_zip(package)
    yield value, database, assets
    coordinator.shutdown()
    value.shutdown()
    database.close()


def add_payload(archive):
    data = b"# plugin implementation\n"
    archive.writestr("payload/site-packages/future_source.py", data)
    archive.writestr(
        "payload/inventory.json",
        json.dumps(
            {
                "schema_version": 1,
                "files": {
                    "site-packages/future_source.py": hashlib.sha256(data).hexdigest()
                },
            }
        ),
    )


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


def test_search_provider_task_validates_at_host_boundary(host, tmp_path, monkeypatch):
    from ohmymeme_plugin_sdk.descriptor import _SEARCH_INPUT, _SEARCH_RESULT

    from ohmymeme.application.plugin import tasks

    value, _, _ = host
    declaration = descriptor()
    plugin_id = "future.search"
    declaration["id"] = plugin_id
    declaration["runtime"]["entry_point"]["name"] = plugin_id
    declaration["engines"]["host_api"] = ">=3.2,<4"
    declaration["actions"] = [{
        "id": "retrieve", "execution": "task", "uses": [],
        "input_schema": _SEARCH_INPUT, "result_schema": _SEARCH_RESULT,
        "task": {"cancellable": True, "concurrency": "single", "resources": []},
    }]
    declaration["contributes"] = [{
        "id": "search", "point": "main.search_provider", "label": "Search",
        "action": "retrieve",
    }]
    package = tmp_path / "search.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("plugin.json", json.dumps(declaration))
        add_payload(archive)
    value.install_zip(package)
    status = value.status(plugin_id)
    assert status["can_use"] is True
    assert status["point_projection"]["points"][0]["renderer"] == "search_provider"
    starts = []
    result = {"version": 1, "hits": [{"id": 1, "score": 0.9}], "error_code": ""}

    def start(*args, **kwargs):
        starts.append(args)
        return SimpleNamespace(call=lambda *_args, **_kwargs: result)

    monkeypatch.setattr(value.executor, "start", start)
    arguments = {"version": 1, "query": "猫", "image_id": 0, "limit": 1}
    with pytest.raises(ValueError, match="search_provider"):
        value.invoke_action(plugin_id, "retrieve", {**arguments, "image_id": 1})
    assert starts == []

    def invoke():
        ref = value.invoke_action(
            plugin_id, "retrieve", arguments, expected_generation=status["generation"]
        )
        value.coordinator.wait(ref["task_id"], 5)
        return value.get_task(ref["task_id"])

    task = invoke()
    assert task["state"] == "completed" and task["result"] == result
    result["hits"] = [{"id": 1, "score": 1}, {"id": 2, "score": 0.8}]
    validating = threading.Event()
    resume = threading.Event()
    validate = tasks.validate_action_result

    def delayed_validation(*args):
        # 固定轮询发生在收到超量结果之后、校验完成之前。
        validating.set()
        assert resume.wait(5)
        return validate(*args)

    monkeypatch.setattr(tasks, "validate_action_result", delayed_validation)
    ref = value.invoke_action(plugin_id, "retrieve", arguments)
    try:
        assert validating.wait(5)
        assert value.get_task(ref["task_id"])["result"] is None
    finally:
        resume.set()
    value.coordinator.wait(ref["task_id"], 5)
    task = value.get_task(ref["task_id"])
    assert task["state"] == "failed" and task["result"] is None


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_task_workspace_retained_until_failed_lease_release_retries(host, monkeypatch):
    value, _, _ = host
    allowed = threading.Event()

    class Lease:
        def poll(self):
            return 0

        def release(self):
            if not allowed.is_set():
                raise RuntimeError("lease_busy")

        def terminate(self):
            pass

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    def start(*args, register_process, **kwargs):
        register_process(Lease())
        return SimpleNamespace(call=lambda *_args, **_kwargs: {})

    monkeypatch.setattr(value.executor, "start", start)
    ref = value.start_task("future.unlisted", "submit", {})
    value.coordinator.wait(ref["task_id"], 5)
    scope = value._tasks[ref["task_id"]]
    assert scope.workspace.is_dir()
    assert value.get_task(ref["task_id"])["error"] == "resource_cleanup_failed"
    allowed.set()
    assert value.coordinator.retry_cleanup(ref["task_id"])
    assert not scope.workspace.exists()


def test_trigger_pin_remains_until_scheduler_releases(host, monkeypatch):
    value, _, _ = host
    original = value.descriptor

    def with_trigger(plugin_id):
        spec, root, declaration = original(plugin_id)
        declaration["triggers"] = [
            {"id": "start", "type": "startup", "action": "submit"}
        ]
        return spec, root, declaration

    monkeypatch.setattr(value, "descriptor", with_trigger)
    generation = value.catalog_state("future.unlisted")["generation"]
    task = value.start_trigger("future.unlisted", "submit", {}, generation)
    value.coordinator.wait(task["task_id"], 5)
    assert value.coordinator.prune_plugin_records(retain=0) == ()
    assert value.task_settled_state(task["task_id"]) == "completed"
    assert value.release_trigger_task(task["task_id"])
    assert task["task_id"] in value.coordinator.prune_plugin_records(retain=0)


@pytest.mark.parametrize("interaction", ["none", "dialog", "native_confirm"])
def test_background_http_start_requires_one_native_confirmation(
    host, monkeypatch, interaction
):
    value, _, _ = host
    plugin_id = "future.unlisted"
    original = value.descriptor

    def declaration(plugin_id):
        spec, root, descriptor = original(plugin_id)
        descriptor["actions"][0].update(background=True, interaction=interaction)
        return spec, root, descriptor

    monkeypatch.setattr(value, "descriptor", declaration)
    generation = value.catalog_state(plugin_id)["generation"]
    confirmations = []
    admitted = []

    def confirm(*identity):
        confirmations.append(identity)
        return len(confirmations) > 1

    def admit(*args, **kwargs):
        admitted.append(args)
        return {"task_id": "accepted"}

    value.bind_user_gesture_check(confirm)
    monkeypatch.setattr(value, "_start_admitted", admit)
    with pytest.raises(ValueError, match="user_gesture_required"):
        value.invoke_action(plugin_id, "submit", {}, expected_generation=generation)
    assert admitted == []
    assert value.invoke_action(
        plugin_id, "submit", {}, expected_generation=generation
    ) == {"task_id": "accepted"}
    assert confirmations == [(plugin_id, "submit")] * 2
    assert len(admitted) == 1

    def confirm_during_upgrade(*_):
        with value.change(plugin_id, "activate"):
            pass
        return True

    value.bind_user_gesture_check(confirm_during_upgrade)
    with pytest.raises(ValueError, match="stale_generation"):
        value.invoke_action(plugin_id, "submit", {}, expected_generation=generation)
    assert len(admitted) == 1


@pytest.mark.parametrize(
    "options",
    [
        {"kind": "directory", "mode": "read"},
        {"kind": "save", "mode": "write", "save_filename": "test.zip"},
    ],
)
def test_host_cleans_operation_path_grants(host, monkeypatch, tmp_path, options):
    value, _, _ = host
    original = value.descriptor
    path_store = PathGrantStore(tmp_path)
    value.bind_path_grants(path_store)
    selected_path = tmp_path / "test.zip" if options["kind"] == "save" else tmp_path

    def select(method, arguments):
        assert method == "pick_path"
        assert arguments == {**options, "lifetime": "operation"}
        return {"selected_paths": [str(selected_path)]}

    value.services.bind_dialog(select)

    def declaration(plugin_id):
        spec, root, descriptor = original(plugin_id)
        descriptor["permissions"]["ui"] = ["dialog"]
        descriptor["actions"][0]["uses"] = ["dialog@1"]
        descriptor["actions"][0]["interaction"] = "dialog"
        descriptor["actions"][0]["task"]["resources"] = []
        return spec, root, descriptor

    spec, _, descriptor = declaration("future.unlisted")
    value.permissions.authorize("future.unlisted", spec["active"], descriptor)
    monkeypatch.setattr(value, "descriptor", declaration)
    value.bind_user_gesture_check(lambda *_: pytest.fail("选择路径不应重复申请权限"))

    def start(plugin_id, root, descriptor, generation, **kwargs):
        class Handle:
            def call(self, method, params, timeout=None):
                return value.worker_call(
                    plugin_id,
                    "callback.call",
                    {
                        "task_id": params["task_id"],
                        "service": "dialog@1",
                        "method": "pick_path",
                        "arguments": {**options, "lifetime": "operation"},
                    },
                    generation,
                )

        return Handle()

    monkeypatch.setattr(value.executor, "start", start)
    task = value.start_task("future.unlisted", "submit", {})
    value.coordinator.wait(task["task_id"], 5)
    result = value.get_task(task["task_id"])
    assert result["state"] == "completed"
    grant = result["result"]["grants"][0]["grant_id"]
    with pytest.raises(ValueError, match="path_grant_denied"):
        path_store.resolve(
            "future.unlisted",
            spec["active"],
            task["task_id"],
            result["generation"],
            grant,
            options["mode"],
            active=True,
            authorized=True,
        )


def test_task_deadline_requests_cancel_and_waits_for_cleanup(host, monkeypatch):
    value, _, _ = host
    original = value.descriptor
    cancelled = threading.Event()
    release = threading.Event()

    def declaration(plugin_id):
        spec, root, descriptor = original(plugin_id)
        descriptor["actions"][0]["deadline_seconds"] = 1
        return spec, root, descriptor

    class Handle:
        def call(self, method, params, timeout=None):
            if method == "task.cancel":
                cancelled.set()
                return {"cancelled": True}
            assert cancelled.wait(5)
            assert release.wait(5)
            return {"imported_ids": [], "rejected": 0}

    monkeypatch.setattr(value, "descriptor", declaration)
    monkeypatch.setattr(value.executor, "start", lambda *args, **kwargs: Handle())
    task = value.start_task("future.unlisted", "submit", {})
    try:
        assert cancelled.wait(5)
        assert value.task_settled_state(task["task_id"]) is None
    finally:
        release.set()
        value.coordinator.wait(task["task_id"], 8)
    assert value.task_settled_state(task["task_id"]) == "cancelled"


def test_startup_activation_metadata_does_not_start_worker(host, monkeypatch):
    value, _, _ = host
    original = value.descriptor
    started = threading.Event()

    def declaration(plugin_id):
        spec, root, descriptor = original(plugin_id)
        descriptor["activation"] = "on_startup"
        return spec, root, descriptor

    monkeypatch.setattr(value, "descriptor", declaration)
    monkeypatch.setattr(value.executor, "start", lambda *args, **kwargs: started.set())
    spec, _, descriptor = declaration("future.unlisted")
    value.permissions.authorize("future.unlisted", spec["active"], descriptor)
    value.attach_executor(value.executor, value.runtime)
    assert value.list_plugins()
    assert not started.is_set()


def test_requests_use_declared_action_and_reject_unknown_before_execution(host):
    # request/task 执行方式不可互换，也不执行任意名称。
    value, _, _ = host
    with pytest.raises(ValueError, match="action_not_declared"):
        value.invoke("future.unlisted", "arbitrary", {})
    with pytest.raises(ValueError, match="action_execution_mismatch"):
        value.invoke("future.unlisted", "submit", {})
    assert not value.executor.starts
    assert value.invoke("future.unlisted", "inspect", {}) == "ready"


@pytest.mark.parametrize(
    "action,entry", [("inspect", "invoke"), ("submit", "start_task")]
)
def test_http_action_generation_must_match_at_task_admission(
    host, monkeypatch, action, entry
):
    value, _, _ = host
    plugin_id = "future.unlisted"
    clicked_generation = value.catalog_state(plugin_id)["generation"]
    start = getattr(value, entry)

    def change_before_admission(*args, **kwargs):
        with value.change(plugin_id):
            pass
        return start(*args, **kwargs)

    monkeypatch.setattr(value, entry, change_before_admission)
    before = set(value._tasks)
    with pytest.raises(ValueError, match="stale_generation"):
        value.invoke_action(
            plugin_id, action, {}, expected_generation=clicked_generation
        )
    assert set(value._tasks) == before
    assert not value.executor.starts

    monkeypatch.setattr(value, entry, start)
    with pytest.raises(ValueError, match="stale_generation"):
        value.invoke_action(
            plugin_id, action, {}, expected_generation=clicked_generation
        )
    assert set(value._tasks) == before
    assert not value.executor.starts
    fresh = value.catalog_state(plugin_id)["generation"]
    assert (
        value.invoke_action(plugin_id, "inspect", {}, expected_generation=fresh)
        == "ready"
    )
    assert value.invoke_action(plugin_id, "inspect", {}) == "ready"


def test_old_iframe_cannot_start_same_named_action_after_plugin_upgrade(host, tmp_path):
    value, _, _ = host
    plugin_id = "future.unlisted"
    callbacks = {}

    class App:
        def route(self, path, method="GET"):
            def register(callback):
                callbacks[method, path] = callback
                return callback

            return register

    bottle = SimpleNamespace(
        request=SimpleNamespace(json={}), response=SimpleNamespace(status=200)
    )
    register_extension_routes(
        SimpleNamespace(_container=SimpleNamespace(extensions=value), _port=51234),
        App(),
        bottle,
    )
    catalog = callbacks["GET", "/api/extensions"]
    invoke = callbacks["POST", "/api/extensions/<plugin_id>/invoke"]
    old = catalog()["data"]["plugins"][0]

    upgraded = descriptor()
    upgraded["version"] = "2.0.0"
    package = tmp_path / "upgraded.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("plugin.json", json.dumps(upgraded))
        add_payload(archive)
    value.install_zip(package)
    current = catalog()["data"]["plugins"][0]
    assert current["generation"] > old["generation"]
    assert current["version"] == "2.0.0"
    assert "submit" in {row["id"] for row in current["descriptor"]["actions"]}

    bottle.request.json = {
        "action": "submit",
        "expected_generation": old["generation"],
    }
    before = set(value._tasks)
    assert invoke(plugin_id)["error"]["code"] == "stale_generation"
    assert bottle.response.status == 409
    assert set(value._tasks) == before
    assert not value.executor.starts

    bottle.request.json["expected_generation"] = current["generation"]
    started = invoke(plugin_id)["data"]["result"]
    assert started["generation"] == current["generation"]
    assert started["task_id"] not in before
    value.coordinator.wait(started["task_id"], 5)
    assert value.executor.starts == [(plugin_id, current["generation"])]


def test_cancel_before_worker_start_never_activates_plugin(host, monkeypatch):
    # 已准入但尚未启动的任务仍属于取消/变更清单。
    value, database, _ = host
    entered, release = threading.Event(), threading.Event()
    run = value.task_runner.run

    def delayed(scope, context):
        # 在真正准备 workspace/worker 前暂停。
        entered.set()
        assert release.wait(5)
        run(scope, context)

    monkeypatch.setattr(value.task_runner, "run", delayed)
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

    def start(
        plugin_id,
        root,
        declaration,
        generation,
        register_process=None,
        grants=None,
        points=None,
        features=None,
    ):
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
        assert value.task_settled_state(task["task_id"]) is None
    finally:
        release.set()
        value.coordinator.wait(task["task_id"], 5)
        for thread in callback_threads:
            thread.join(5)
    assert value.get_task(task["task_id"])["state"] == "completed"
    assert value.task_settled_state(task["task_id"]) == "completed"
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
    value = _host(
        config,
        coordinator,
        lambda: None,
        runtime=Runtime(),
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
    )
    value.bind_confirm_permissions(lambda *_: True)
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
        add_payload(archive)
    value.install_zip(package)
    assert value.migrate_settings("future.unlisted") == {"path": "fixture-path"}
    assert value.migrate_settings("future.unlisted") == {"path": "fixture-path"}
    config.set("hotkey", "ctrl+shift+y")
    config.save()
    restarted = _host(
        config,
        coordinator,
        lambda: None,
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
    )
    assert restarted.settings.has_legacy()
    archive = config.data_dir / "plugin-data/legacy/config.v1.json"
    assert archive.read_bytes() == original
    assert json.loads(archive.read_bytes())["unrecognized"] == [1, 2]


# 同一个插件的多个服务共享启用状态，策略和连接参数彼此隔离。
def test_plugin_services_share_plugin_switch(host, tmp_path, monkeypatch):
    value, _, _ = host
    declaration = descriptor()
    declaration["services"] = [
        dict(
            id=name,
            protocol="object-store",
            version=1,
            uses=[],
            open_schema={"type": "object"},
        )
        for name in ("one", "two")
    ]
    catalog = value.connections.catalog
    monkeypatch.setattr(catalog, "descriptor", lambda _: (None, None, declaration))
    monkeypatch.setattr(
        catalog,
        "status",
        lambda _: dict(descriptor=declaration, can_use=True, reason=""),
    )
    plugin = declaration["id"]
    old = dict(plugin_id=plugin, service_id="one", arguments={"key": "saved"})
    second = dict(plugin_id=plugin, service_id="two", arguments={})
    value.config.save_patch({"sync_connection": old, "sync_auto_sync": True})
    assert [item["can_use"] for item in value.object_stores()] == [True, True]
    first, other = value.object_stores()
    assert first["policy"]["sync_auto_sync"] and not other["policy"]["sync_auto_sync"]
    policy = dict(other["policy"], sync_threads=6, sync_delete_remote=True)
    with pytest.raises(ValueError, match="stale_generation"):
        value.save_sync_policy(plugin, "two", 1, policy)
    with pytest.raises(ValueError, match="service_not_declared"):
        value.save_sync_policy(plugin, "absent", 0, policy)
    assert value.save_sync_policy(plugin, "two", 0, policy) == policy
    assert value.object_stores()[0] == first
    assert value.config.get("sync_connection") == old
    assert value.select_connection(second, enabled_only=True) == second
    assert value.select_connection({}) == {}
    restored = Config(tmp_path / "config.json", tmp_path / "data")
    assert restored.get("sync_targets") == [old]
    assert restored.get("sync_policies")[plugin] == {
        "one": first["policy"],
        "two": policy,
    }
    assert restored.get("sync_connection") == {}
    assert value.select_connection({**old, "arguments": {}}, enabled_only=True) == old
    monkeypatch.setattr(
        catalog,
        "status",
        lambda _: dict(
            descriptor=declaration, can_use=False, reason="provider_disabled"
        ),
    )
    assert not any(item["can_use"] for item in value.object_stores())
    with pytest.raises(ValueError, match="service_unavailable"):
        value.select_connection(second, enabled_only=True)
    declaration["services"] = []
    assert value.object_stores() == []


def test_service_selection_migration_uses_unknown_plugin_alias_and_patch(
    tmp_path, monkeypatch
):
    # 宿主对旧字段名、别名和值补丁均无预置知识，强选项不能丢失。
    source = tmp_path / "config.json"
    source.write_text(
        json.dumps(
            {"retired_choice": "old-strong", "sync_threads": 7, "sync_auto_sync": True}
        ),
        encoding="utf-8",
    )
    config = Config(source, tmp_path / "data")
    coordinator = OperationCoordinator()
    value = _host(
        config,
        coordinator,
        lambda: None,
        github_source_factory=GithubSource,
        validate_payload=payload_digest,
    )
    value.bind_confirm_permissions(lambda *_: True)
    declaration = descriptor()
    declaration["settings"]["schema"] = {
        "type": "object",
        "properties": {"strong": {"type": "boolean", "default": False}},
        "additionalProperties": False,
    }
    declaration["services"] = [
        {
            "id": "remote",
            "protocol": "object-store",
            "version": 1,
            "open_schema": {"type": "object", "additionalProperties": False},
            "uses": [],
        }
    ]
    declaration["migrations"] = [
        {
            "id": "previous-service",
            "from": "legacy-service-selection-v1",
            "source": "retired_choice",
            "aliases": {"old-strong": {"strong": True}},
            "service": "remote",
        }
    ]
    package = tmp_path / "selection.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("plugin.json", json.dumps(declaration))
        add_payload(archive)
    value.install_zip(package)
    installed = value.packages.list()
    monkeypatch.setattr(
        value.packages,
        "list",
        lambda: [{"id": "broken.plugin", "schema_version": 3}, *installed],
    )
    original_descriptor = value.connections.catalog.descriptor

    def descriptor_with_broken(plugin_id):
        if plugin_id == "broken.plugin":
            raise ValueError("invalid descriptor")
        return original_descriptor(plugin_id)

    monkeypatch.setattr(value.connections.catalog, "descriptor", descriptor_with_broken)
    from ohmymeme.domain.sync_targets import sync_policy

    other = dict(sync_policy(config, "other.plugin", "other"), sync_threads=4)
    config.save_patch({"sync_policies": {"other.plugin": {"other": other}}})
    assert value.resolve_connection() == {
        "plugin_id": "future.unlisted",
        "service_id": "remote",
        "arguments": {},
    }
    assert sync_policy(config, "future.unlisted", "remote")["sync_threads"] == 7
    assert sync_policy(config, "future.unlisted", "remote")["sync_auto_sync"] is True
    assert sync_policy(config, "other.plugin", "other") == other
    assert value.settings.read(
        "future.unlisted", declaration["settings"]["schema"]
    ) == {"strong": True}
    assert value.select_connection({}) == {}
    # 模拟基础设置重置，新选择清空后旧档不能再次自动选中远端。
    config.set("sync_connection", None)
    assert value.resolve_connection() == {}


def test_long_lived_transactional_access_does_not_reserve_library_group(
    host, monkeypatch
):
    # 监听类任务的整个寿命不应阻塞本地重扫，写回调另有真实短事务。
    value, _, _ = host
    actual_descriptor = value.descriptor

    def transactional(plugin_id):
        spec, root, declaration = actual_descriptor(plugin_id)
        declaration["actions"][0]["task"]["resources"] = ["library.transaction"]
        return spec, root, declaration

    entered, release, rescanned = (
        threading.Event(),
        threading.Event(),
        threading.Event(),
    )

    def start(*args, **kwargs):
        assert "library.import@1/import_grouped_batch" in kwargs["features"]

        class Handle:
            def call(self, method, params, timeout=None):
                if method == "task.cancel":
                    return {"ok": True}
                entered.set()
                assert release.wait(5)
                return {"imported_ids": [], "rejected": 0}

        return Handle()

    monkeypatch.setattr(value, "descriptor", transactional)
    monkeypatch.setattr(value.executor, "start", start)
    task = value.start_task("future.unlisted", "submit", {})
    try:
        assert entered.wait(5)
        value.coordinator.start("cache.rescan", lambda _context: rescanned.set())
        value.coordinator.wait("cache.rescan", 5)
        assert rescanned.is_set()
        assert value.get_task(task["task_id"])["state"] == "running"
        scope = value._tasks[task["task_id"]]
        (scope.workspace / "image.png").write_bytes(value.executor.image)
        changes = []
        value.on_library_changed = lambda: changes.append(True)
        arguments = {
            "collection_path": ["批次", "分组"],
            "items": [
                {"client_id": "1", "path": "image.png", "original_name": "image.png"}
            ],
        }
        for status in ("imported", "linked", "already_member"):
            result = value.worker_call(
                "future.unlisted",
                "callback.call",
                {
                    "task_id": task["task_id"],
                    "service": "library.import@1",
                    "method": "import_grouped_batch",
                    "arguments": arguments,
                },
            )
            assert result["results"][0]["status"] == status
            arguments["batch_token"] = result["batch_token"]
            if status == "imported":
                arguments["collection_path"][1] = "另一组"
            else:
                arguments["collection_token"] = result["collection_token"]
        assert changes == [True, True]
    finally:
        release.set()
        value.coordinator.wait(task["task_id"], 5)


def test_legacy_records_have_explicit_schema_for_mixed_management_lists(host):
    # 旧 installed.json 未存 schema_version，不能让前端拒绝整份新旧混合目录。
    value, _, _ = host
    state = value.packages._read_state()
    state["plugins"]["old.extension"] = {
        "origin": "installed",
        "active": "old",
        "versions": {"old": {"api_version": 1, "version": "0.0.1"}},
    }
    value.packages._write_state(state)
    rows = {row["id"]: row for row in value.list_plugins()}
    assert rows["old.extension"]["schema_version"] == 1
    assert not rows["old.extension"]["can_use"]
    assert rows["future.unlisted"]["schema_version"] == 3
    assert rows["future.unlisted"]["can_use"]


def test_declared_action_timeout_reaches_worker_call(host, monkeypatch):
    # request 预算优先取动作声明，未声明时回落 30。
    value, _, _ = host
    actual = value.descriptor
    calls = []

    def declared(plugin_id):
        spec, root, declaration = actual(plugin_id)
        declaration["actions"][1]["timeout_seconds"] = 120
        return spec, root, declaration

    def start(*args, **kwargs):
        class Handle:
            def call(self, method, params, timeout=None):
                calls.append((method, timeout))
                return "ready"

        return Handle()

    monkeypatch.setattr(value, "descriptor", declared)
    monkeypatch.setattr(value.executor, "start", start)
    assert value.invoke("future.unlisted", "inspect", {}) == "ready"
    assert calls == [("action.invoke", 120)]
    monkeypatch.setattr(value, "descriptor", actual)
    assert value.invoke("future.unlisted", "inspect", {}) == "ready"
    assert calls[-1] == ("action.invoke", 30)
    with pytest.raises(ValueError, match="action_execution_mismatch"):
        value.invoke("future.unlisted", "submit", {})


def test_task_action_keeps_unbounded_worker_call(host, monkeypatch):
    # task 生命周期由协调器与取消控制，不套用单次请求预算。
    value, _, _ = host
    calls = []

    def start(*args, **kwargs):
        class Handle:
            def call(self, method, params, timeout=None):
                calls.append((method, timeout))
                return {"imported_ids": [], "rejected": 0}

        return Handle()

    monkeypatch.setattr(value.executor, "start", start)
    task = value.start_task("future.unlisted", "submit", {})
    value.coordinator.wait(task["task_id"], 5)
    assert value.get_task(task["task_id"])["state"] == "completed"
    assert calls == [("action.invoke", None)]


def test_github_authorization_precedes_network_and_uses_sidecar_tags(host, monkeypatch):
    # 保持第三方仅本地 ZIP；官方新 ID 不需要宿主白名单，ABI 来源为 sidecar。
    from contextlib import nullcontext
    from unittest.mock import Mock

    from ohmymeme import __repository__

    value, _, _ = host
    plugin_repo = "OhMyMeme/OhMyMeme-Plugins"
    factory = Mock()
    monkeypatch.setattr(value.installer, "github_source_factory", factory)
    for repo in (__repository__, "other/repository"):
        with pytest.raises(ValueError, match="github_source_not_authorized"):
            value.inspect_github(repo, "v1", "unknown.remote")
        with pytest.raises(ValueError, match="github_source_not_authorized"):
            value.install_github(repo, "v1", "unknown.remote", "platform.zip")
    factory.assert_not_called()
    monkeypatch.setattr(
        value.runtime,
        "target_tags",
        lambda: ("cp314-cp314-win_amd64", "py3-none-any"),
        raising=False,
    )
    factory.return_value.inspect.return_value = {"assets": []}
    assert value.inspect_github(plugin_repo.lower(), "", "unknown.remote") == {
        "assets": []
    }
    factory.assert_called_once_with(
        value.config.data_dir, ("cp314-cp314-win_amd64", "py3-none-any")
    )
    factory.return_value.inspect.assert_called_once_with(
        plugin_repo, None, "unknown.remote"
    )
    factory.reset_mock()
    published = {"ref": "plugin-release-17", "candidates": []}
    factory.return_value.discover.return_value = published
    assert value.discover_github() == published
    factory.assert_called_once_with(
        value.config.data_dir, ("cp314-cp314-win_amd64", "py3-none-any")
    )
    factory.return_value.discover.assert_called_once_with(plugin_repo)

    fetched = Mock(
        package_file="package.zip",
        metadata={
            "ref": published["ref"],
            "version": "1.0.0",
            "target_tag": "cp314-cp314-win_amd64",
        },
    )
    factory.return_value.fetch.return_value = nullcontext(fetched)
    install_zip = Mock()
    monkeypatch.setattr(value.installer, "install_zip", install_zip)
    preview = "a" * 64
    assert (
        value.install_github(
            None, published["ref"], "unknown.remote", "platform.zip", preview=preview
        )
        == install_zip.return_value
    )
    factory.return_value.fetch.assert_called_once_with(
        plugin_repo, published["ref"], "unknown.remote", "platform.zip", preview=preview
    )
    install_zip.assert_called_once_with(
        fetched.package_file,
        source=fetched.metadata,
        cancelled=None,
        expected_installation=(None, None, None),
        target_tag=fetched.metadata["target_tag"],
    )
