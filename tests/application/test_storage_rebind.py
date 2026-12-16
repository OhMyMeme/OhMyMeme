import io
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from ohmymeme.composition.container import Container
from ohmymeme.adapters.filesystem.folder_moves import FolderMover
from ohmymeme.application.library.folder_convergence import (
    converge_duplicate_names,
    converge_memberships,
)
from ohmymeme.application.library.folders import FolderSyncService
from ohmymeme.adapters.filesystem.folder_scan import FolderScanner
from ohmymeme.adapters.sqlite.folders import FolderPersistence
from ohmymeme.application.library.watch import FolderWatch
from ohmymeme.application.library.transactions import (
    LibraryWriteGate,
    RemoteMutationReentrantError,
)
from ohmymeme.adapters.sqlite.events import EventStore
from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.domain.imports import ImportBytes
from ohmymeme.adapters.filesystem.storage_recovery import StorageRecovery
from ohmymeme.presentation.desktop.window_manager import WebUI


@pytest.fixture
def storage(tmp_path):
    # 仅组装存储所需对象，不启动 Container、GUI、watchdog 或插件 worker。
    container = object.__new__(Container)
    container.config = Config(tmp_path / "config.json", tmp_path / "data")
    container.assets = AssetPaths(container.config.data_dir, container.config.cache_dir)
    container.db = MemeDB(container.config.db_path)
    container.remote_mutations = LibraryWriteGate(container.config.data_dir)
    container.events = EventStore(container.db, lambda _topic: [])
    container.build_manifest = Mock()
    webui = SimpleNamespace(
        _container=container,
        _cfg=container.config,
        _library=Mock(),
        _pywebview=Mock(),
        _folder_watch=None,
        _file_cache={"old": "path"},
    )
    api = container.create_settings_controller(webui, Mock())
    yield container, webui, api
    container.db.close()
    container.remote_mutations.close()


def _png():
    # 生成可由真实导入服务校验的最小图片。
    output = io.BytesIO()
    Image.new("RGB", (2, 2), "red").save(output, "PNG")
    return output.getvalue()


def test_existing_sink_and_mover_follow_shared_assets(storage, tmp_path):
    # 切换前创建的 sink/仓储/mover 必须跟随同一个 assets，而非重建才生效。
    container, webui, api = storage
    assets = container.assets
    sink = container.create_import_sink()
    mover = FolderMover(assets, container.db)
    old = assets.cache_dir
    target = tmp_path / "external"
    assert api.apply_storage_dir(str(target))["ok"]
    assert container.assets is assets
    assert sink._service._files._assets is assets
    assert sink._service._files._repository.assets is assets
    assert sink._service._files.cache_dir == target
    result = sink.import_bytes(ImportBytes(_png(), "one.png"))
    row = container.db.get_by_id(result.imported_ids[0])
    assert (target / row["filename"]).is_file()
    assert not (old / row["filename"]).exists()
    assert mover.ensure_dir("new-group") is None
    assert (target / "new-group").is_dir()
    assert not (old / "new-group").exists()
    assert not webui._file_cache


def test_rebind_requires_existing_owned_lease(storage, tmp_path):
    # 共享根发布验证现有 lease，不偷偷再次 admission。
    container, _, _ = storage
    old = container.assets.cache_dir
    container.config.set("cache_dir", str(tmp_path / "new"))
    with pytest.raises(RemoteMutationReentrantError):
        container.rebind_storage(None)
    assert container.assets.cache_dir == old
    with container.remote_mutations.mutation("test") as lease:
        container.rebind_storage(lease)
    assert container.assets.cache_dir == tmp_path / "new"


def test_rebind_publishes_root_when_animation_cache_write_fails(storage, tmp_path, monkeypatch):
    # 派生标记写入失败不能阻止已提交的配置切换。
    import sqlite3

    container, _, _ = storage
    container.config.set("cache_dir", str(tmp_path / "new"))
    failure = Mock(side_effect=sqlite3.OperationalError("busy"))
    monkeypatch.setattr(container.db, "invalidate_animation_rows", failure)
    with container.remote_mutations.mutation("test") as lease:
        container.rebind_storage(lease)
    failure.assert_called_once()
    assert container.assets.cache_dir == tmp_path / "new"


def test_storage_switch_waits_for_existing_raw_import(storage, tmp_path, monkeypatch):
    # 非协调导入由既有导入锁排空，迁移不会把临时文件和终态拆到两个根。
    container, webui, api = storage
    service = container.create_import_service()
    entered, release, switching = (threading.Event() for _ in range(3))
    validate = service._validate
    results, switches = [], []

    def blocked_validate(request):
        # 原始服务已持 _IMPORT_LOCK 后暂停，等待切换请求到达。
        entered.set()
        assert release.wait(2)
        return validate(request)

    def stop():
        # 记录切换线程已排空 watcher、尚未进入迁移临界区。
        switching.set()
        return True

    monkeypatch.setattr(service, "_validate", blocked_validate)
    webui._folder_watch = Mock(stop=Mock(side_effect=stop))
    target = tmp_path / "new"
    importer = threading.Thread(
        target=lambda: results.append(service.import_bytes(ImportBytes(_png(), "one")))
    )
    switcher = threading.Thread(
        target=lambda: switches.append(api.apply_storage_dir(str(target), True))
    )
    importer.start()
    try:
        assert entered.wait(1)
        switcher.start()
        assert switching.wait(1)
        assert container.assets.cache_dir != target
    finally:
        release.set()
        importer.join(2)
        if switcher.ident is not None:
            switcher.join(2)
    assert not importer.is_alive() and not switcher.is_alive()
    assert switches[0]["ok"]
    row = container.db.get_by_id(results[0].imported_ids[0])
    assert (target / row["filename"]).is_file()


def test_watch_is_drained_before_storage_admission(storage, tmp_path):
    # stop 期间可以获取 mutation，证明调用方未持同一 lease 等待监控任务。
    container, webui, api = storage
    calls = []

    def stop():
        # 模拟排空任务需要短暂取得同一协调器。
        with container.remote_mutations.mutation("watch-drain"):
            calls.append("drained")
        return True

    webui._folder_watch = Mock(stop=Mock(side_effect=stop))
    target = tmp_path / "new"
    assert api.apply_storage_dir(str(target))["ok"]
    assert calls == ["drained"]
    webui._folder_watch.rebind.assert_called_once_with(target)
    webui._folder_watch.start.assert_called_once()


def test_undrained_watch_rejects_switch(storage, tmp_path):
    # 超时未排空时保留旧根，不启动第二个监听工作线程。
    container, webui, api = storage
    old = container.assets.cache_dir
    webui._folder_watch = Mock(stop=Mock(return_value=False))
    assert not api.apply_storage_dir(str(tmp_path / "new"))["ok"]
    assert container.assets.cache_dir == old
    assert not container.remote_mutations.get_transcript()
    webui._folder_watch.start.assert_not_called()


def test_busy_storage_admission_restores_watch_at_old_root(storage, tmp_path):
    # 其他写操作未排空时，切换等待同一写门并保留旧根。
    container, webui, api = storage
    entered, release = threading.Event(), threading.Event()

    def mutation():
        # 模拟另一个线程持有库写操作。
        with container.remote_mutations.mutation("other"):
            entered.set()
            assert release.wait(2)

    worker = threading.Thread(target=mutation)
    worker.start()
    switches = []
    stopped = threading.Event()
    switcher = None
    try:
        assert entered.wait(1)
        webui._folder_watch = Mock(stop=Mock(side_effect=lambda: stopped.set() or True))
        old = container.assets.cache_dir
        switcher = threading.Thread(
            target=lambda: switches.append(api.apply_storage_dir(str(tmp_path / "new")))
        )
        switcher.start()
        assert stopped.wait(1)
        assert container.assets.cache_dir == old
    finally:
        release.set()
        worker.join(2)
        if switcher is not None:
            switcher.join(2)
    assert switches[0]["ok"]
    webui._folder_watch.rebind.assert_called_once_with(tmp_path / "new")
    webui._folder_watch.start.assert_called_once()


def test_concurrent_storage_switch_rejected_before_watch_stop(storage, tmp_path):
    # 根对象的切换锁覆盖排空与恢复，第二个调用不能抢先恢复 watcher。
    container, webui, api = storage
    webui._folder_watch = Mock()
    with container.assets.storage_switch_lock:
        assert not api.apply_storage_dir(str(tmp_path / "new"))["ok"]
    webui._folder_watch.stop.assert_not_called()


def test_committed_config_manifest_failure_keeps_new_root(storage, tmp_path):
    # Config 已持久化后发布失败仍前滚根和缓存，重启 marker 保留。
    container, webui, api = storage
    old = container.assets.cache_dir
    source = old / "nested" / "item.png"
    source.parent.mkdir()
    source.write_bytes(b"payload")
    container.build_manifest.side_effect = OSError("publish failed")
    target = tmp_path / "new"
    result = api.apply_storage_dir(str(target), True)
    assert not result["ok"]
    assert container.config.cache_dir == container.assets.cache_dir == target
    assert (target / "nested" / "item.png").read_bytes() == b"payload"
    assert not source.exists()
    assert not webui._file_cache
    assert container.remote_mutations.generation == 1
    recovery = StorageRecovery(container.config.data_dir, target)
    assert recovery.marker_path.exists()
    assert recovery.recover_before_database(target)
    assert recovery.finish_manifest(Mock())


def test_config_save_failure_keeps_old_assets(storage, tmp_path, monkeypatch):
    # 持久化失败先回滚文件和 Config，不发布新根。
    container, _, api = storage
    old = container.assets.cache_dir
    source = old / "item.png"
    source.write_bytes(b"payload")
    monkeypatch.setattr(Config, "save", Mock(side_effect=OSError("disk full")))
    target = tmp_path / "new"
    assert not api.apply_storage_dir(str(target), True)["ok"]
    assert container.config.cache_dir == container.assets.cache_dir == old
    assert source.read_bytes() == b"payload"
    assert not (target / "item.png").exists()
    assert container.remote_mutations.generation == 0


@pytest.mark.parametrize("marker_kind", ["storage", "import"])
def test_pending_recovery_marker_is_not_overwritten(storage, tmp_path, marker_kind):
    # 未完成的恢复必须先处理，禁止新迁移覆盖旧根事务的 marker。
    container, _, api = storage
    old = container.assets.cache_dir
    marker = (
        StorageRecovery(container.config.data_dir, old).marker_path
        if marker_kind == "storage"
        else container.assets.recovery_marker_path
    )
    marker.write_bytes(b"pending recovery")
    assert not api.apply_storage_dir(str(tmp_path / "new"))["ok"]
    assert marker.read_bytes() == b"pending recovery"
    assert container.config.cache_dir == container.assets.cache_dir == old


def test_metadata_marker_failure_after_config_commit_rebinds_forward(
    storage, tmp_path, monkeypatch
):
    # db_committed marker 写失败也以已经持久化的 Config 为权威，不回到旧根。
    container, webui, api = storage
    target = tmp_path / "new"
    write_record = StorageRecovery._write_record

    def fail_committed_record(recovery):
        # 保留磁盘上的 metadata_committing marker，模拟发布阶段断电窗口。
        if recovery._record["phase"] == "db_committed":
            raise OSError("marker failed")
        return write_record(recovery)

    monkeypatch.setattr(StorageRecovery, "_write_record", fail_committed_record)
    assert not api.apply_storage_dir(str(target))["ok"]
    assert container.assets.cache_dir == container.config.cache_dir == target
    assert not webui._file_cache
    monkeypatch.setattr(StorageRecovery, "_write_record", write_record)
    restarted = StorageRecovery(container.config.data_dir, target)
    assert restarted.recover_before_database(target)
    assert restarted.finish_manifest(Mock())


def test_folder_pipeline_has_one_admission_and_fixed_root(storage):
    # 扫描与重建在同一 lease 内，回调无法重入；根只在 admission 后读取一次。
    container, _, _ = storage
    roots = []
    folders = FolderSyncService(
        container.config,
        FolderPersistence(container.db),
        FolderScanner(),
        container.build_manifest,
        assets=container.assets,
        mutation_coordinator=container.remote_mutations,
    )

    def scan(root):
        # 模拟扫描器，确认它已位于协调器内部。
        roots.append(root)
        with pytest.raises(RemoteMutationReentrantError):
            container.remote_mutations.acquire("nested")
        return 1

    folders._rebuild = Mock(side_effect=lambda root: roots.append(root) or {})
    assert folders.scan_and_rebuild(scan) == (1, {})
    assert roots == [container.assets.cache_dir] * 2
    assert [
        event["event"] for event in container.remote_mutations.get_transcript()
    ] == ["acquire", "commit", "release"]


def test_webui_scan_and_rebuild_use_raw_import_inside_single_admission(storage):
    # 真实扫描方法在一次准入中使用 raw service，避免逐文件二次准入失败。
    container, _, _ = storage
    source = container.assets.cache_dir / "group" / "original.png"
    source.parent.mkdir()
    source.write_bytes(_png())
    container.folders = FolderSyncService(
        container.config,
        FolderPersistence(container.db),
        FolderScanner(),
        container.build_manifest,
        assets=container.assets,
        mutation_coordinator=container.remote_mutations,
        import_service_factory=container.create_import_service,
        converge_names=lambda _root: converge_duplicate_names(
            container.db, FolderMover(container.assets, container.db)
        ),
        converge_members=lambda _root: converge_memberships(
            container.db, FolderMover(container.assets, container.db)
        ),
    )
    webui = object.__new__(WebUI)
    webui._container = container
    webui._library = SimpleNamespace(has_meme_filename=Mock(return_value=False))
    webui._decode_stego = None
    assert webui.rescan_cache()
    rows = container.db.search()
    assert len(rows) == 1
    assert rows[0]["rel_path"] == "group"
    assert container.assets.resolve(rows[0]["filename"], "group").is_file()
    transcript = container.remote_mutations.get_transcript()
    assert [event["event"] for event in transcript] == ["acquire", "commit", "release"]


def test_watch_rebind_refuses_live_worker(tmp_path, monkeypatch):
    # 未排空线程保留句柄，不能在旧 job 活着时切根或启动新线程。
    watch = FolderWatch(tmp_path / "old", Mock(), watcher_factory=Mock())
    worker = Mock(is_alive=Mock(return_value=True))
    watch._thread = worker
    monkeypatch.setattr("ohmymeme.application.library.watch._JOIN_TIMEOUT", 0)
    assert not watch.stop()
    assert watch._thread is worker
    with pytest.raises(RuntimeError, match="尚未排空"):
        watch.rebind(tmp_path / "new")
    with pytest.raises(RuntimeError, match="尚未排空"):
        watch.start()
    worker.is_alive.return_value = False
    assert watch.stop()
    watch.rebind(tmp_path / "new")
    assert watch._cache_dir == tmp_path / "new"


@pytest.mark.parametrize("cross_volume", [False, True])
def test_local_migration_preserves_empty_dirs(tmp_path, monkeypatch, cross_volume):
    # 空目录和非空目录均写入本地 optional dirs，同卷与跨卷行为一致。
    old, target, data = tmp_path / "old", tmp_path / "new", tmp_path / "data"
    (old / "empty" / "child").mkdir(parents=True)
    (old / "thumbnails" / "ignored").mkdir(parents=True)
    (old / "full").mkdir()
    (old / "full" / "one.png").write_bytes(b"payload")
    recovery = StorageRecovery(data, old)
    monkeypatch.setattr(recovery, "_same_volume", lambda *_: not cross_volume)
    assert recovery.migrate(target, True, Mock(), Mock()) == 1
    assert (target / "empty" / "child").is_dir()
    assert not (target / "thumbnails").exists()
    assert (target / "full" / "one.png").read_bytes() == b"payload"


def test_local_directory_rollback_only_removes_created_empty_dirs(tmp_path):
    # 目标既有目录、用户后来写入非空的目录都不能由回滚删除。
    old, target, data = tmp_path / "old", tmp_path / "new", tmp_path / "data"
    for relative in ("owned", "existing", "later"):
        (old / relative).mkdir(parents=True)
    (target / "existing").mkdir(parents=True)
    recovery = StorageRecovery(data, old)
    recovery.begin(target, True)
    recovery.copy_files()
    (target / "later" / "user.txt").write_text("keep", encoding="utf-8")
    StorageRecovery(data, old).recover_before_database(old)
    assert not (target / "owned").exists()
    assert (target / "existing").is_dir()
    assert (target / "later" / "user.txt").read_text(encoding="utf-8") == "keep"


def test_old_marker_without_optional_dirs_remains_recoverable(tmp_path):
    # 历史 version 1 marker 没有 dirs 时仍按既有阶段前滚。
    old, target, data = tmp_path / "old", tmp_path / "new", tmp_path / "data"
    old.mkdir()
    (old / "one.png").write_bytes(b"payload")
    recovery = StorageRecovery(data, old)
    recovery.begin(target, True)
    recovery._record.pop("dirs")
    recovery.copy_files()
    recovery._record["phase"] = "metadata_committing"
    recovery._write_record()
    restarted = StorageRecovery(data, target)
    assert restarted.recover_before_database(target)
    assert restarted.finish_manifest(Mock())
    assert (target / "one.png").read_bytes() == b"payload"
