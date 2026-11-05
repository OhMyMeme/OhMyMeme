# pyright: basic

"""应用对象图和生命周期。"""

import json
import shutil
import threading
from pathlib import Path

from ohmymeme.application.settings import Settings
from ohmymeme.application.sync.service import SyncService
from ohmymeme.core.adapters.sqlite.library import MemeDbLibraryPort
from ohmymeme.core.assets import AssetPaths, ResourceLocator, is_safe_filename
from ohmymeme.core.config import Config
from ohmymeme.core.database import MemeDB
from ohmymeme.core.imports import HostImportSink, ImageImportService, _decode_stego
from ohmymeme.core.manifest import build as build_manifest
from ohmymeme.core.manifest_format import ManifestService
from ohmymeme.core.plugins.isolated_runtime import IsolatedRuntime, Supervisor
from ohmymeme.core.recovery import StorageRecovery
from ohmymeme.integrations.platform.hotkey import GlobalHotkey
from ohmymeme.integrations.platform.system import is_auto_start_enabled, set_auto_start
from ohmymeme.integrations.platform.tray import TrayManager
from ohmymeme.services.lifecycle import LifecycleResources, LifecycleService

from .backup import BackupService
from .extension_host import ExtensionHost
from .folder_moves import FolderMover
from .folder_sync import FolderSyncService
from .library import LibraryService
from .operation_coordinator import OperationCoordinator
from .pull_commit_service import PullCommitService
from .remote_mutation_coordinator import RemoteMutationCoordinator


class Container:
    """唯一完整应用对象图创建点。"""

    def __init__(self, root=None, worker_runtime_root=None):
        root = Path(root) if root is not None else None
        self._worker_runtime_root = worker_runtime_root
        config_path = root / "config.json" if root else None
        data_dir = root / "data" if root else None
        self.config = Config(config_path, data_dir)
        self.remote_mutations = RemoteMutationCoordinator(self.config.data_dir)
        try:
            self._initialize_components()
        except BaseException:
            self.remote_mutations.close()
            raise

    def _initialize_components(self):
        cache_root = self.config.cache_dir
        self.recovery = StorageRecovery(self.config.data_dir, cache_root)
        self.recovery.recover_before_database(cache_root)
        self.db = MemeDB(self.config.db_path)
        self.assets = AssetPaths(self.config.data_dir, cache_root)
        self._manifest_lock = threading.RLock()
        ImageImportService(self.db, self.assets, self.build_manifest).recover()
        self.pull_commit = PullCommitService(
            self.assets,
            self._apply_pull_projection,
            self._write_manifest_projection,
            self.build_manifest,
            self._pull_metadata_committed,
        )
        self.pull_commit.recover()
        self.resource_locator = ResourceLocator.for_runtime(self.config.data_dir)
        self.catalog = LibraryService(
            self.config,
            MemeDbLibraryPort(self.db),
            self.build_manifest,
            mutation_coordinator=self.remote_mutations,
            folder_mover=FolderMover(self.assets, self.db),
        )
        self.folders = FolderSyncService(
            self.config,
            self.db,
            self.build_manifest,
            assets=self.assets,
            mutation_coordinator=self.remote_mutations,
            import_service_factory=lambda decoder: self.create_import_service(
                decoder, coordinated=False
            ),
            decode_stego=_decode_stego,
        )
        self.settings = Settings(self.config, is_auto_start_enabled, set_auto_start)
        self.sync = SyncService(
            self.config,
            self.db,
            self.build_manifest,
            self._write_manifest_data,
            self.remote_mutations,
        )
        self._closed = False
        self._closing = False
        self._close_resources = None
        self._last_shutdown = None
        self._close_lock = threading.Lock()
        self.operations = OperationCoordinator(self._retry_shutdown)
        self.backups = BackupService(
            self.config,
            self.db,
            self.build_manifest,
            self.remote_mutations,
            self.operations,
        )
        self.extensions = ExtensionHost(
            self.config, self.operations, self.create_import_sink
        )
        self.extensions.services.bind_library(
            self._extension_snapshot,
            self._extension_export_file,
            self._extension_apply_metadata,
            self._extension_describe,
        )
        runtime = IsolatedRuntime(
            self._worker_runtime_root
            if self._worker_runtime_root is not None
            else self.resource_locator.worker_runtime_dir
        )

        def extension_request(plugin_id, generation, method, params):
            # 通道身份和代次由监管器绑定，不由插件参数选择。
            return self.extensions.worker_call(
                plugin_id, method, params, generation=generation
            )

        def extension_notification(plugin_id, generation, method, params):
            # 仅转交当前任务的公共进度/日志通知。
            self.extensions.worker_notify(
                plugin_id, method, params, generation=generation
            )

        executor = Supervisor(
            runtime,
            on_request=extension_request,
            on_notification=extension_notification,
        )
        self.extensions.attach_executor(executor, runtime)
        self.sync.bind_extensions(self.extensions)
        self.recovery.finish_manifest(self.build_manifest)

    # 公共图库快照不依赖任何同步后端或传输插件。
    def _extension_snapshot(self):
        with self.remote_mutations.mutation("extension.library.snapshot"):
            self.build_manifest()
            return json.loads(self.assets.manifest_path.read_text(encoding="utf-8"))

    # 导出只复制到操作临时目录，调用方看不到缓存根或数据库路径。
    def _extension_export_file(self, filename, destination):
        if not is_safe_filename(filename):
            raise ValueError("unsafe_filename")
        with self.assets.storage_switch_lock:
            with self.remote_mutations.mutation("extension.library.export"):
                row = self.db.get_by_filename(filename)
                if row is None:
                    raise ValueError("asset_missing")
                source = self.assets.resolve(filename, row["rel_path"])
                if source.stat().st_size > 64 * 1024 * 1024:
                    raise ValueError("asset_too_large")
                shutil.copyfile(source, destination)

    # 验证后复用公共排序/分组投影，仍由宿主掌握图库提交和 lease。
    def _extension_describe(self, ids):
        # 返回真实入库身份，内容解码/去重之后也不猜测文件名或原始哈希。
        rows = []
        for meme_id in dict.fromkeys(ids):
            item = self.db.get_by_id(meme_id)
            if item is not None:
                rows.append(
                    {
                        "id": item["id"],
                        "filename": item["filename"],
                        "sha256": item["file_hash"],
                        "size": item["file_size"],
                    }
                )
        return rows

    # 验证后复用公共排序/分组投影，仍由宿主掌握图库提交和 lease。
    def _extension_apply_metadata(self, data):
        service = ManifestService()
        projection = (
            service.parse_json(data)
            if isinstance(data, (str, bytes))
            else service.parse_data(data)
        )
        with self.remote_mutations.mutation("extension.library.metadata") as lease:
            self.sync.apply_remote_order(projection.to_data(), lease=lease)
            self.sync.apply_remote_collections(projection.to_data(), lease=lease)
            self.build_manifest()
            lease.commit()

    def rebind_storage(self, lease):
        # 已持 mutation 的调用方原位发布新根；不重新 admission。
        from ohmymeme.core.imports import _IMPORT_LOCK

        self.remote_mutations.validate_lease(lease)
        with _IMPORT_LOCK:
            self.assets.rebind_cache(self.config.cache_dir)

    def build_manifest(self) -> None:
        # 串行化本实例的数据库投影与发布，保持导入和恢复立即提交
        with self._manifest_lock:
            assets = AssetPaths(self.config.data_dir, self.config.cache_dir)
            build_manifest(db=self.db, assets=assets)

    def _apply_pull_projection(self, projection):
        self.db.apply_remote_pull_metadata(projection.to_data())

    def _write_manifest_projection(self, projection):
        self._write_manifest_data(projection.to_data())

    def _write_manifest_data(self, data: dict) -> None:
        from ohmymeme.core import manifest

        # 与重建共用可重入发布锁，不重进远端变更协调器
        with self._manifest_lock:
            assets = AssetPaths(self.config.data_dir, self.config.cache_dir)
            manifest._write(data, assets=assets)

    def _pull_metadata_committed(self, record):
        # 与运行期 pull 共用完整状态期望，旧 basename 行不构成提交证据
        return PullCommitService.metadata_matches(self.db, record)

    def create_webui(self, update_debug=False, silent_start=False):
        from ohmymeme.presentation.desktop.window_manager import WebUI

        webui = WebUI(self, update_debug, silent_start)
        return webui

    def create_import_service(self, decode_stego=None, coordinated=True):
        return ImageImportService(
            self.db,
            self.assets,
            self.build_manifest,
            decode_stego,
            self.remote_mutations if coordinated else None,
        )

    def create_raw_import_service(self):
        return self.create_import_service(coordinated=False)

    def create_import_sink(self, decode_stego=None, coordinated=True):
        return HostImportSink(self.create_import_service(decode_stego, coordinated))

    def create_hotkey(self):
        return GlobalHotkey()

    def create_tray(self, on_show, on_quit, source_mode):
        return TrayManager(on_show=on_show, on_quit=on_quit, source_mode=source_mode)

    def close(self, hotkey=None, tray=None, webui=None, lifecycle=None):
        with self._close_lock:
            if self._closed:
                return self._last_shutdown
            if not self._closing:
                self._closing = True
                self._close_resources = (hotkey, tray, webui, lifecycle)
        return self._drain_close()

    def _retry_shutdown(self):
        with self._close_lock:
            if not self._closing or self._closed:
                return
        self._drain_close()

    def _drain_close(self):
        report = self.operations.shutdown()
        with self._close_lock:
            self._last_shutdown = report
            if self._closed:
                return report
            resources = self._close_resources
            if report.shutdown_blocked:
                window = resources[2] if resources is not None else None
            else:
                self._closed = True
                self._closing = False
                window = None
        if report.shutdown_blocked:
            if window is not None:
                window.hide()
            return report
        self.extensions.shutdown()
        if resources is None:
            self.remote_mutations.close()
            return report
        hotkey, tray, webui, lifecycle = resources
        if lifecycle is None:
            lifecycle = LifecycleService(
                LifecycleResources(hotkey, tray, webui, self.db, self.config)
            )
        try:
            lifecycle.close()
        finally:
            self.remote_mutations.close()
        return report
