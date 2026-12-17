import hashlib
import io
import json
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.import_files import ImportFiles
from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.adapters.filesystem.manifest_store import ManifestFiles
from ohmymeme.adapters.media.import_decoder import ImportDecoder
from ohmymeme.adapters.plugins.service_files import PluginFiles
from ohmymeme.adapters.plugins.settings_store import PluginSettingsStore
from ohmymeme.adapters.plugins.storage import StorageService
from ohmymeme.adapters.sqlite.imports import ImportMetadata
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.imports.service import HostImportSink, ImageImportService
from ohmymeme.application.library.manifest import build
from ohmymeme.application.operations.contracts import ResourceKind
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.application.plugin.services.host import HostServices as _HostServices

HostServices = partial(
    _HostServices, storage_factory=StorageService, service_files=PluginFiles()
)


class _Operation:
    # 纯上下文替身记录 lease 的获取和释放。
    def __init__(self):
        self.cancel_requested = False
        self.leases = []

    # 回调期间保留租约，发生异常也必须释放。
    @contextmanager
    def lease(self, resource):
        self.leases.append(resource)
        try:
            yield
        finally:
            self.leases.remove(resource)


# 所有图片由本地 PIL 生成，不访问用户文件。
def _png():
    data = io.BytesIO()
    Image.new("RGBA", (2, 3), (255, 0, 0, 255)).save(data, "PNG")
    return data.getvalue()


# 使用真正数据库、资产路径、manifest 与导入服务，但不启动应用或 runtime。
@pytest.fixture
def host(tmp_path):
    data = tmp_path / "host"
    data.mkdir()
    cache = data / "cache"
    cache.mkdir()
    db = MemeDB(data / "memes.db")
    assets = AssetPaths(data, cache)
    store = PluginSettingsStore(
        data,
        encrypt=lambda value: "encrypted:" + value,
        decrypt=lambda value: value.removeprefix("encrypted:"),
    )
    operation = _Operation()
    workspace = tmp_path / "workspace"
    (workspace / "out").mkdir(parents=True)
    (workspace / "out" / "a.png").write_bytes(_png())
    package = tmp_path / "package"
    package.mkdir()
    uses = ["library.import@1", "config@1", "storage@1", "dialog@1", "resource@1"]
    action = {"id": "media.collect", "uses": uses}
    descriptor = {
        "actions": [action],
        "settings": {
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "label": {"type": "string", "default": "default"},
                    "credential": {"type": "string", "x-secret": True},
                },
            }
        },
        "resources": [],
    }
    scope = SimpleNamespace(
        workspace=workspace,
        package_dir=package,
        action=action,
        operation=operation,
        active=True,
        cancel_requested=lambda: False,
    )
    from ohmymeme.application.library.transactions import LibraryWriteGate

    gate = LibraryWriteGate(assets.data_dir)
    service = ImageImportService(
        ImportMetadata(db, None),
        ImportFiles(assets),
        lambda: build(db, ManifestFiles(assets, atomic_json_write)),
        ImportDecoder(),
        mutation_coordinator=gate,
    )

    # 工厂本身也必须在数据库 lease 内执行。
    def sink_factory():
        assert ResourceKind.DATABASE in operation.leases
        return HostImportSink(service)

    services = HostServices(sink_factory, store)
    state = SimpleNamespace(
        data=data,
        db=db,
        assets=assets,
        store=store,
        service=service,
        scope=scope,
        descriptor=descriptor,
        services=services,
    )
    try:
        yield state
    finally:
        db.close()


# 调用时使用宿主绑定的虚构插件身份，不从请求体读取 namespace。
def _call(host, service, method, arguments, plugin_id="example.unlisted"):
    return host.services.dispatch(
        plugin_id, host.descriptor, host.scope, service, method, arguments
    )


# 未知插件通过真实 sink 提交图片，数据库、缓存与 manifest 必须一致。
def test_unknown_plugin_imports_workspace_image_into_real_library(host):
    result = _call(
        host,
        "library.import@1",
        "import_batch",
        {"items": [{"path": "out/a.png", "original_name": "a.png"}]},
    )
    rows = host.db.get_all()
    assert result == {"imported_ids": [rows[0]["id"]], "rejected": 0}
    assert rows[0]["original_name"] == "a"
    assert (host.assets.cache_dir / rows[0]["filename"]).read_bytes() == _png()
    manifest = json.loads(host.assets.manifest_path.read_bytes())
    assert manifest["memes"][0]["filename"] == rows[0]["filename"]
    assert host.scope.operation.leases == []
    assert str(host.assets.cache_dir) not in json.dumps(result)


@pytest.fixture
def grouped(host):
    # 仅替换分组提交，保留真实工作区检查和租约。
    host.scope.action.update(
        execution="task", task={"resources": ["library.transaction"]}
    )
    host.scope.revision = "r1"
    host.sink = Mock()
    host.services._sink_factory = lambda: host.sink
    host.request = {
        "collection_path": ["批次", "子组"],
        "items": [{"client_id": "a", "path": "out/a.png", "original_name": "a.png"}],
    }
    host.submit = partial(_call, host, "library.import@1", "import_grouped_batch")
    host.reply = {
        "parent_id": 10,
        "collection_id": 11,
        "collection_path": ["批次2", "子组"],
        "results": [{"client_id": "a", "status": "linked", "meme_id": 7}],
    }
    host.sink.import_grouped_batch.return_value = host.reply
    return host


def test_grouped_import_retry_and_rejection(grouped):
    # 同一修订跨任务复用身份，改名后的实际路径由图库返回。
    host = grouped
    host.request["items"][0].update(tags=["猫"], position=0)
    first = host.submit(host.request)
    call = host.sink.import_grouped_batch.call_args
    request, metadata = call.args[0][0]
    assert request.path == (host.scope.workspace / "out/a.png").resolve()
    assert metadata == {"client_id": "a", "tags": ["猫"], "position": 0}
    assert call.kwargs["parent_id"] is call.kwargs["collection_id"] is None
    assert not call.kwargs["cancelled"]()
    tokens = {key: first[key] for key in ("batch_token", "collection_token")}
    assert all(tokens.values())
    assert set(first) == {"collection_path", "results", *tokens}
    host.scope.task_id = "retry"
    host.reply["collection_path"] = ["已改名", "新名称"]
    retry = host.submit({**host.request, **tokens})
    assert retry == {**first, "collection_path": ["已改名", "新名称"]}
    call = host.sink.import_grouped_batch.call_args
    assert (call.kwargs["parent_id"], call.kwargs["collection_id"]) == (10, 11)
    host.reply.update(
        parent_id=None,
        collection_id=None,
        results=[{"client_id": "a", "status": "rejected", "reason": "invalid_image"}],
    )
    for supplied in ({}, {"batch_token": tokens["batch_token"]}, tokens):
        response = host.submit({**host.request, **supplied})
        for key in tokens:
            assert response[key] == supplied.get(key, "")
    assert not host.scope.operation.leases
    host.sink.import_batch.assert_not_called()


def test_grouped_import_rejects_swapped_or_stale_tokens(grouped):
    # 校验身份、包修订、父子关系和宿主重启边界。
    host = grouped
    first = host.submit(host.request)
    host.reply.update(parent_id=20, collection_id=21)
    other = host.submit(host.request)
    child = first["collection_token"]
    request = dict(host.request, batch_token=first["batch_token"], collection_token=child)
    host.sink.reset_mock()
    for token in ("", "10.fake", child, other["batch_token"]):
        with pytest.raises(ValueError, match="invalid_import_token"):
            host.submit(dict(request, batch_token=token))
    with pytest.raises(ValueError, match="invalid_import_token"):
        host.submit(dict(host.request, collection_token=child))
    with pytest.raises(ValueError, match="invalid_import_token"):
        host.submit(request, plugin_id="example.other")
    host.scope.revision = "r2"
    with pytest.raises(ValueError, match="invalid_import_token"):
        host.submit(request)
    host.scope.revision = "r1"
    host.services = HostServices(lambda: host.sink, host.store)
    with pytest.raises(ValueError, match="invalid_import_token"):
        host.submit(request)
    assert not host.sink.mock_calls


def test_grouped_import_checks_all_items_before_lease(grouped):
    # 任一非法条目阻止整批提交，不能由插件注入持久身份。
    host = grouped
    item = host.request["items"][0]
    for patch in (
        {"collection_path": ["a"]},
        {"collection_path": ["a/b", "c"]},
        {"collection_path": ["a", "thumbnails"]},
        {"parent_id": 1},
        {"items": [item, item]},
        {"items": []},
    ):
        with pytest.raises(ValueError):
            host.submit({**host.request, **patch})
    for patch in (
        {"position": True},
        {"position": -1},
        {"position": 2**63},
        {"tags": [3]},
        {"tags": "abc"},
        {"path": "../outside"},
        {"original_name": "../name"},
        {"client_id": ""},
    ):
        with pytest.raises(ValueError):
            host.submit(dict(host.request, items=[{**item, **patch}]))
    host.scope.action["task"]["resources"] = ["library.read"]
    with pytest.raises(ValueError, match="resource_declaration_required"):
        host.submit(host.request)
    assert not host.sink.mock_calls


# 无效图片仍由 sink 计为 rejected，adapter 不引入另一套 decoder。
def test_corrupt_image_rejection_and_decoder_error_belong_to_sink(host):
    bad = host.scope.workspace / "out" / "bad.png"
    bad.write_bytes(b"not-a-png")
    assert _call(
        host,
        "library.import@1",
        "import_batch",
        {"items": [{"path": "out/bad.png", "original_name": "bad.png"}]},
    ) == {"imported_ids": [], "rejected": 1}

    # 模拟用户数据触发 sink 内部异常，不允许 adapter 吞掉或改写。
    def fail_decoder(_data):
        raise RuntimeError("decoder data failure")

    carrier = io.BytesIO()
    Image.new("RGB", (1, 1)).save(carrier, "GIF")
    (host.scope.workspace / "out" / "carrier.gif").write_bytes(
        carrier.getvalue() + b"STG3"
    )
    host.service._decoder = ImportDecoder(fail_decoder)
    with pytest.raises(RuntimeError, match="decoder data failure"):
        _call(
            host,
            "library.import@1",
            "import_batch",
            {"items": [{"path": "out/carrier.gif", "original_name": "a.gif"}]},
        )
    assert host.scope.operation.leases == []
    assert host.db.get_all() == []


# 不安全路径与不存在的文件不能抵达真实 sink。
@pytest.mark.parametrize(
    "path", ["../outside.png", "/outside.png", "C:/outside.png", "out\\a.png", "x"]
)
def test_import_rejects_escape_and_nonfiles(host, path):
    with pytest.raises(ValueError, match="unsafe_service_path"):
        _call(
            host,
            "library.import@1",
            "import_batch",
            {"items": [{"path": path, "original_name": "a.png"}]},
        )
    assert host.db.get_all() == []
    assert not list(host.assets.cache_dir.iterdir())


# 符号链接和 Windows junction 的最终目标必须仍在作用域根内。
def test_import_rejects_resolved_symlink_escape(host, tmp_path, monkeypatch):
    outside = tmp_path / "outside.png"
    outside.write_bytes(_png())
    target = host.scope.workspace / "out" / "escape.png"
    original = type(target).resolve

    # 模拟已解析的越界链接，不依赖 Windows 创建符号链接的系统权限。
    def resolve(path, *args, **kwargs):
        return outside if path == target else original(path, *args, **kwargs)

    monkeypatch.setattr(type(target), "resolve", resolve)
    with pytest.raises(ValueError, match="unsafe_service_path"):
        _call(
            host,
            "library.import@1",
            "import_batch",
            {"items": [{"path": "out/escape.png", "original_name": "a.png"}]},
        )
    assert host.db.get_all() == []


# 三种失效信号均必须在产生持久变更前拒绝。
@pytest.mark.parametrize("reason", ["inactive", "cancelled", "operation-cancelled"])
def test_inactive_or_cancelled_scope_cannot_import(host, reason):
    if reason == "inactive":
        host.scope.active = False
    elif reason == "cancelled":
        host.scope.cancel_requested = lambda: True
    else:
        host.scope.operation.cancel_requested = True
    with pytest.raises(ValueError, match="operation_(inactive|cancelled)"):
        _call(
            host,
            "library.import@1",
            "import_batch",
            {"items": [{"path": "out/a.png", "original_name": "a.png"}]},
        )
    assert host.db.get_all() == []


# 固定服务和方法仍需当前动作显式声明 uses。
def test_services_require_uses_and_reject_unknown_methods(host):
    host.scope.action = {"uses": []}
    with pytest.raises(ValueError, match="service_not_declared"):
        _call(host, "config@1", "read", {})
    host.scope.action = {"uses": ["config@1", "unknown@1"]}
    with pytest.raises(ValueError, match="unsupported_service_method"):
        _call(host, "unknown@1", "read", {})
    with pytest.raises(ValueError, match="unsupported_service_method"):
        _call(host, "config@1", "execute", {})


# schema 和命名空间均来自宿主绑定值，插件只可读取自身明文密钥。
def test_config_only_changes_own_namespace_and_schema(host):
    assert _call(host, "config@1", "read", {}) == {"label": "default"}
    updated = _call(
        host,
        "config@1",
        "patch",
        {
            "patch": {
                "label": "own",
                "credential": {"operation": "set", "value": "secret"},
            }
        },
    )
    assert updated == {"label": "own", "credential": {"configured": True}}
    assert _call(host, "config@1", "read", {}) == {
        "label": "own",
        "credential": "secret",
    }
    assert _call(host, "config@1", "read", {}, "example.other") == {"label": "default"}
    with pytest.raises(ValueError, match="invalid_service_arguments"):
        _call(host, "config@1", "read", {"plugin_id": "example.other"})
    with pytest.raises(ValueError, match="Invalid plugin settings"):
        _call(host, "config@1", "patch", {"patch": {"foreign": "value"}})
    disk = (host.data / "plugin-data/example.unlisted/settings.json").read_text()
    assert "encrypted:" in disk
    assert host.scope.operation.leases == []


# KV 独立持久化且可在新 adapter 中重用，不污染配置 schema。
def test_shared_secret_transfer_requires_host_dialog_grant(host):
    # 插件只能请求，不能靠自报 approved 获取其他设置中的密钥。
    host.scope.action["uses"].append("settings.transfer@1")
    transfers = Mock()
    transfers.export.return_value = {"base": {}, "plugins": {}, "mappings": []}
    host.services.bind_transfers(transfers)
    with pytest.raises(ValueError, match="secret_transfer_denied"):
        _call(host, "settings.transfer@1", "export", {"include_secrets": True})
    host.services.bind_dialog(lambda *_args: {"approved": True})
    assert (
        _call(host, "settings.transfer@1", "export", {"include_secrets": True})
        == transfers.export.return_value
    )
    transfers.export.assert_called_once_with("example.unlisted", True)
    with pytest.raises(ValueError, match="invalid_service_arguments"):
        _call(
            host,
            "settings.transfer@1",
            "export",
            {"include_secrets": True, "approved": True},
        )


def test_library_projection_only_returns_workspace_exports_and_real_identities(host):
    # 导出不返回缓存根；身份查询按真实 ID，不能把 bool 当作整数 ID。
    host.scope.action["uses"].append("library@1")
    manifest = {"version": 4, "memes": [], "collections": []}
    identities = [{"id": 7, "filename": "actual.png", "sha256": "a" * 64, "size": 4}]

    def export(name, destination):
        assert ResourceKind.DATABASE in host.scope.operation.leases
        assert name == "requested.png"
        destination.write_bytes(b"data")

    commit = Mock()
    describe = Mock(return_value=identities)
    host.services.bind_library(lambda: manifest, export, commit, describe)
    assert _call(host, "library@1", "snapshot", {}) == manifest
    exported = _call(host, "library@1", "export_file", {"filename": "requested.png"})
    assert exported["size"] == 4
    assert (host.scope.workspace / exported["path"]).read_bytes() == b"data"
    assert not Path(exported["path"]).is_absolute()
    assert _call(host, "library@1", "describe", {"ids": [7]}) == {"assets": identities}
    describe.assert_called_once_with([7])
    with pytest.raises(ValueError, match="invalid_service_arguments"):
        _call(host, "library@1", "describe", {"ids": [True]})
    assert _call(host, "library@1", "apply_metadata", {"manifest": manifest}) == {
        "ok": True
    }
    commit.assert_called_once_with(manifest)


def test_staged_metadata_does_not_reduce_wire_capacity_to_ipc_frame_limit(host):
    # 旧传输允许 64MiB 清单，公共 16MiB IPC 只传工作区文件引用。
    from ohmymeme_plugin_sdk.rpc import encode_frame

    host.scope.action["uses"].append("library@1")
    manifest = {
        "version": 4,
        "memes": [],
        "collections": [],
        "extra": "x" * (17 * 1024 * 1024),
    }
    received = []
    host.services.bind_library(
        lambda: manifest, Mock(), lambda data: received.append(len(data)), Mock()
    )
    snapshot = _call(host, "library@1", "snapshot_file", {})
    assert snapshot["size"] > 16 * 1024 * 1024
    assert len(encode_frame({"result": snapshot})) < 1024
    assert _call(
        host, "library@1", "apply_metadata_file", {"path": snapshot["path"]}
    ) == {"ok": True}
    assert received == [snapshot["size"]]
    with pytest.raises(ValueError):
        _call(host, "library@1", "apply_metadata_file", {"path": "../outside.json"})


# KV 独立持久化且可在新 adapter 中重用，不污染配置 schema。
def test_service_files_failures_remove_only_current_output(tmp_path, monkeypatch):
    # 大小失败和导出失败不残留半成品，也不删除工作区既有文件。
    from ohmymeme.adapters.plugins import service_files

    files = PluginFiles()
    keep = tmp_path / "keep.json"
    keep.write_bytes(b"preserve")
    monkeypatch.setattr(service_files, "MAX_SHARED_METADATA_BYTES", 2)
    with pytest.raises(ValueError, match="metadata_too_large"):
        files.snapshot(tmp_path, {"too": "large"})
    with pytest.raises(ValueError, match="metadata_too_large"):
        files.read_metadata(tmp_path, "keep.json")

    def fail(_name, destination):
        destination.write_bytes(b"partial")
        raise OSError("export failed")

    with pytest.raises(OSError, match="export failed"):
        files.export_file(tmp_path, "image.png", fail)
    assert list(tmp_path.iterdir()) == [keep]
    assert keep.read_bytes() == b"preserve"


def test_snapshot_adapter_preserves_json_and_digest(tmp_path):
    # 输出仍为 UTF-8 JSON 与原文件 SHA-256，不改变公共 wire 投影。
    files = PluginFiles()
    data = {"name": "测试", "values": [1, False]}
    result = files.snapshot(tmp_path, data)
    output = tmp_path / result["path"]
    assert json.loads(output.read_bytes()) == data
    assert result["size"] == output.stat().st_size
    assert result["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()


def test_storage_persists_json_separately_with_namespace_isolation(host):
    value = {"items": [1, True, None], "nested": {"label": "cached"}}
    assert _call(host, "storage@1", "put", {"key": "cache", "value": value}) == {
        "ok": True
    }
    host.services = HostServices(lambda: None, host.store)
    assert _call(host, "storage@1", "get", {"key": "cache"}) == {
        "found": True,
        "value": value,
    }
    assert _call(host, "storage@1", "get", {"key": "cache"}, "example.other") == {
        "found": False,
        "value": None,
    }
    assert _call(host, "config@1", "read", {}) == {"label": "default"}
    assert (host.data / "plugin-data/example.unlisted/kv.json").exists()
    assert _call(host, "storage@1", "delete", {"key": "cache"}) == {"deleted": True}
    assert _call(host, "storage@1", "delete", {"key": "cache"}) == {"deleted": False}


def test_storage_quota_rejects_without_changing_existing_values(host, monkeypatch):
    # 超出键数或序列化字节上限时原有内容保持不变。
    from ohmymeme.adapters.plugins import storage

    monkeypatch.setattr(storage, "MAX_STORAGE_KEYS", 1)
    monkeypatch.setattr(storage, "MAX_STORAGE_BYTES", 40)
    _call(host, "storage@1", "put", {"key": "one", "value": "ok"})
    usage = _call(host, "storage@1", "usage", {})
    assert usage["keys"] == 1 and usage["bytes"] <= 40
    with pytest.raises(ValueError, match="storage_quota_exceeded"):
        _call(host, "storage@1", "put", {"key": "two", "value": "x"})
    with pytest.raises(ValueError, match="storage_quota_exceeded"):
        _call(host, "storage@1", "put", {"key": "one", "value": "x" * 100})
    assert _call(host, "storage@1", "get", {"key": "one"})["value"] == "ok"


# 资源解析只返回已声明且摘要匹配的插件安装文件。
def test_local_resource_checks_declaration_package_and_digest(host):
    resource = host.scope.package_dir / "tool.bin"
    resource.write_bytes(b"plugin owned resource")
    host.descriptor["resources"] = [
        {
            "id": "tool",
            "path": "tool.bin",
            "sha256": hashlib.sha256(resource.read_bytes()).hexdigest(),
        }
    ]
    assert _call(host, "resource@1", "resolve", {"id": "tool"}) == {
        "path": str(resource.resolve())
    }
    with pytest.raises(ValueError, match="resource_not_declared"):
        _call(host, "resource@1", "resolve", {"id": "undeclared"})
    resource.write_bytes(b"changed resource")
    with pytest.raises(ValueError, match="resource_digest_mismatch"):
        _call(host, "resource@1", "resolve", {"id": "tool"})
    host.descriptor["resources"][0]["path"] = "../workspace/out/a.png"
    with pytest.raises(ValueError, match="unsafe_service_path"):
        _call(host, "resource@1", "resolve", {"id": "tool"})


# 网络资源必须明确拒绝，不能触发下载、安装或启动程序。
def test_network_resource_is_explicitly_unsupported(host):
    host.descriptor["resources"] = [{"id": "tool", "url": "https://example.invalid/x"}]
    with pytest.raises(ValueError, match="unsupported_network_resource"):
        _call(host, "resource@1", "resolve", {"id": "tool"})


# 对话框只转发通用协议，无原生注入时明确不可用。
def test_dialog_is_injected_and_has_no_source_fields(host):
    with pytest.raises(ValueError, match="permission_not_declared:dialog"):
        _call(host, "dialog@1", "confirm", {"message": "Continue?"})
    host.scope.action["interaction"] = "dialog"
    with pytest.raises(ValueError, match="service_unavailable:dialog@1"):
        _call(host, "dialog@1", "confirm", {"message": "Continue?"})
    calls = []

    # 记录纯函数对话框请求，不打开任何系统窗口。
    def dialog(method, arguments):
        calls.append((method, arguments))
        return {"confirmed": True}

    host.services = HostServices(lambda: None, host.store, dialog=dialog)
    assert _call(host, "dialog@1", "confirm", {"message": "Continue?"}) == {
        "confirmed": True
    }
    assert calls == [("confirm", {"message": "Continue?"})]
    with pytest.raises(ValueError, match="invalid_service_arguments"):
        _call(host, "dialog@1", "pick_path", {"source": "injected"})


# 使用真实协调器证明 sink 回调未完成时 shutdown 仍受数据库 lease 阻挡。
def test_real_sink_keeps_database_lease_until_manifest_finishes(host):
    committing = Event()
    release = Event()
    coordinator = OperationCoordinator()
    result = []

    # 让真实导入停在 manifest 提交中，避免用异步结果假装操作已完成。
    def manifest():
        committing.set()
        release.wait()
        build(host.db, ManifestFiles(host.assets, atomic_json_write))

    service = ImageImportService(
        ImportMetadata(host.db, None),
        ImportFiles(host.assets),
        manifest,
        ImportDecoder(),
        mutation_coordinator=host.service._mutation_coordinator,
    )
    services = HostServices(lambda: HostImportSink(service), host.store)

    # 宿主为任务绑定协调器提供的真实 operation 上下文。
    def worker(context):
        host.scope.operation = context
        result.append(
            services.dispatch(
                "example.unlisted",
                host.descriptor,
                host.scope,
                "library.import@1",
                "import_batch",
                {"items": [{"path": "out/a.png", "original_name": "a.png"}]},
            )
        )

    key = "plugin:example.unlisted:media.collect:00000000-0000-0000-0000-000000000001"
    task = coordinator.start(key, worker, group="library")
    try:
        assert committing.wait(timeout=2)
        report = coordinator.shutdown(timeout=0)
        assert report.shutdown_blocked
        assert report.inventory.database_leases == 1
        assert report.timed_out == (task.task_id,)
        release.set()
        assert coordinator.wait(key, timeout=2).inventory.database_leases == 0
        assert result[0]["rejected"] == 0
        assert len(result[0]["imported_ids"]) == 1
        assert not coordinator.shutdown(timeout=1).shutdown_blocked
    finally:
        release.set()
        coordinator.shutdown(timeout=2)
