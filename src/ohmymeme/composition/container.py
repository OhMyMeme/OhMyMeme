# pyright: basic

"""应用对象图和生命周期。"""

import json
import shutil
import threading
from dataclasses import replace
from pathlib import Path

from ohmymeme.adapters.config_store import Config
from ohmymeme.adapters.filesystem.assets import (
    AssetPaths,
    ResourceLocator,
    is_safe_filename,
)
from ohmymeme.adapters.filesystem.backup_archive import BackupArchive
from ohmymeme.adapters.filesystem.folder_moves import FolderMover
from ohmymeme.adapters.filesystem.folder_scan import FolderScanner
from ohmymeme.adapters.filesystem.import_files import ImportFiles
from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.adapters.filesystem.manifest_store import ManifestFiles
from ohmymeme.adapters.filesystem.media_locator import (
    AnimationHeader,
    media_file_version,
)
from ohmymeme.adapters.filesystem.pull_commit import PullCommitService
from ohmymeme.adapters.filesystem.storage_recovery import StorageRecovery
from ohmymeme.adapters.media.import_decoder import (
    ImportDecoder,
    decode_stego,
    inspect_animation,
)
from ohmymeme.adapters.media.preview import render_preview
from ohmymeme.adapters.network.fetch_policy import FetchPolicy
from ohmymeme.adapters.platform.hotkey import GlobalHotkey
from ohmymeme.adapters.platform.system import is_auto_start_enabled, set_auto_start
from ohmymeme.adapters.platform.tray import TrayManager
from ohmymeme.adapters.plugins.github_source import GithubSource
from ohmymeme.adapters.plugins.isolated_runtime import (
    IsolatedRuntime,
    Supervisor,
    payload_digest,
)
from ohmymeme.adapters.plugins.package_store import PackageStore
from ohmymeme.adapters.plugins.path_grants import PathGrantStore
from ohmymeme.adapters.plugins.permissions import PermissionStore
from ohmymeme.adapters.plugins.repository_store import PluginRepositoryStore
from ohmymeme.adapters.plugins.settings_store import PluginSettingsStore
from ohmymeme.adapters.plugins.storage import StorageService
from ohmymeme.adapters.sqlite.events import EventStore
from ohmymeme.adapters.sqlite.folders import FolderPersistence
from ohmymeme.adapters.sqlite.imports import ImportMetadata
from ohmymeme.adapters.sqlite.library import MemeDbLibraryPort
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.backup import BackupService
from ohmymeme.application.imports.service import HostImportSink, ImageImportService
from ohmymeme.application.library import manifest
from ohmymeme.application.library.animation import AnimationIndex
from ohmymeme.application.library.folder_convergence import converge_duplicate_names
from ohmymeme.application.library.folders import FolderSyncService
from ohmymeme.application.library.service import LibraryService
from ohmymeme.application.library.transactions import LibraryWriteGate
from ohmymeme.application.lifecycle import LifecycleResources, LifecycleService
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.application.plugin.automation import Automation
from ohmymeme.application.plugin.commands import CommandRegistry
from ohmymeme.application.plugin.host import ExtensionHost
from ohmymeme.application.settings import Settings
from ohmymeme.application.sync.service import SyncService
from ohmymeme.domain.manifest import ManifestService
from ohmymeme.ports.pull_commit import metadata_matches


class Container:
    """唯一完整应用对象图创建点。"""

    def create_window_controller(self, webui, role):
        # 屏蔽原生窗口对象，只注入受控窗口能力。
        from ohmymeme.presentation.desktop.api.controllers.window import (
            WindowController,
        )
        from ohmymeme.presentation.desktop.api.shared import _webview_adapter

        return WindowController(
            _webview_adapter(webui),
            role,
            lambda: webui.open_settings(),
            lambda: None,
            lambda: webui.hide(),
            lambda: webui.minimize(),
        )

    def create_system_controller(self, webui, settings_window=False):
        # 平台日志、更新和生命周期能力由组合根连接。
        import logging

        from ohmymeme import __version__
        from ohmymeme.adapters.filesystem.log_export import export_logs
        from ohmymeme.application.update.desktop import UpdateActions
        from ohmymeme.presentation.desktop.api.controllers.system import (
            SystemController,
        )
        from ohmymeme.presentation.desktop.api.shared import (
            _webview_adapter,
            log_snapshot,
        )

        logger = logging.getLogger(__name__)

        def log(message, level):
            # 仅选择既有 logger 方法，保持前端日志级别语义。
            getattr(logger, level, logger.info)(message)

        def save_logs():
            # 文件选择与内存日志快照由对应能力提供。
            return export_logs(
                lambda: _webview_adapter(webui).file_dialog(
                    "main",
                    "save",
                    file_types=("文本文件 (*.txt)",),
                    save_filename="OhMyMeme-logs.txt",
                ),
                log_snapshot,
            )

        actions = UpdateActions(
            self.updates,
            __version__,
            lambda: webui._update_debug,
            lambda: webui._schedule_quit(),
        )
        return SystemController(
            actions,
            log,
            save_logs,
            lambda: webui.rescan_cache(),
        )

    def create_sync_controller(self, webui, settings_window=False):
        # 同步服务和主窗口刷新能力由组合根注入。
        from ohmymeme.application.sync.desktop import DesktopSync
        from ohmymeme.presentation.desktop.api.controllers.sync import SyncController
        from ohmymeme.presentation.desktop.api.shared import _webview_adapter

        def refresh():
            # 仅设置窗口拉取成功后刷新主窗口。
            _webview_adapter(webui).evaluate_main(
                "refreshMemes();refreshTags();refreshCollections();"
            )

        return SyncController(
            DesktopSync(self.sync, self.config, self.catalog, refresh), settings_window
        )

    def create_settings_controller(self, webui, settings):
        # 注入实际存储恢复、目录校验、备份及窗口能力。
        from ohmymeme.adapters.filesystem.delete_journal import DeleteJournal
        from ohmymeme.adapters.filesystem.storage_stats import storage_statistics
        from ohmymeme.application.storage import StorageSwitch
        from ohmymeme.presentation.desktop.api.controllers.settings import (
            SettingsController,
        )
        from ohmymeme.presentation.desktop.api.shared import (
            _storage_dir_validation,
            _webview_adapter,
        )

        def invalidate():
            # 共享根变化后失效路径缓存。
            cache = getattr(webui, "_file_cache", None)
            if cache is not None:
                cache.clear()

        def storage():
            # watcher 可被窗口生命周期替换，调用时读取当前实例。
            return StorageSwitch(
                webui._cfg,
                self.assets,
                self.remote_mutations,
                StorageRecovery,
                _storage_dir_validation,
                self.rebind_storage,
                self.build_manifest,
                lambda: getattr(webui, "_folder_watch", None),
                invalidate,
                lambda: _webview_adapter(webui).evaluate_main("refreshMemes();"),
                storage_statistics,
                lambda: any(self.assets.data_dir.glob(".ohmymeme-cleanup-*.json"))
                or DeleteJournal(
                    self.assets, self.db, self.build_manifest
                ).path.exists(),
            )

        return SettingsController(
            settings,
            lambda hotkey, persist: webui._on_hotkey_change(hotkey, persist),
            storage,
            lambda: self.backups,
            lambda kind, **options: _webview_adapter(webui).file_dialog(
                "main", kind, **options
            ),
        )

    def create_import_controller(self, catalog, import_paths, webui, surface):
        # 扫描文件与原生选择器由外部能力接入同一导入用例。
        from ohmymeme.adapters.filesystem.import_scan import scan_import_folder
        from ohmymeme.adapters.network.original_image import (
            downloaded_image,
            local_image_path,
        )
        from ohmymeme.adapters.platform.clipboard_import import clipboard_import_source
        from ohmymeme.application.imports.desktop import ImportActions
        from ohmymeme.presentation.desktop.api.controllers.imports import (
            ImportController,
        )
        from ohmymeme.presentation.desktop.api.shared import (
            _webview_adapter,
        )

        return ImportController(
            ImportActions(
                import_paths,
                scan_import_folder,
                catalog,
                clipboard_import_source,
                local_image_path,
                lambda url: downloaded_image(self.fetch_policy.fetch_bytes, url),
            ),
            lambda kind, **options: _webview_adapter(webui).file_dialog(
                surface, kind, **options
            ),
        )

    def drag_from_window(self, path, window, can_start):
        # 由实际接收按下事件的窗体发起原生拖放。
        from ohmymeme.adapters.platform.native_drag import start_native_drag

        return start_native_drag(path, window, can_start)

    def create_media_controller(self, catalog, webui):
        # 平台媒体能力只在组合根绑定，应用用例不依赖具体适配器。
        from ohmymeme.adapters.filesystem.delete_journal import DeleteJournal
        from ohmymeme.adapters.filesystem.media_deletion import MediaDeletion
        from ohmymeme.adapters.platform import clipboard, native_drag
        from ohmymeme.application.library.delete import DeleteMedia
        from ohmymeme.application.library.media import MediaActions
        from ohmymeme.presentation.desktop.api.controllers.media import MediaController
        from ohmymeme.presentation.desktop.api.shared import _webview_adapter
        from ohmymeme.presentation.desktop.media import find_meme_file, forget_meme_file

        def locate(filename, meme_id):
            # 定位仍按图库 ID 获取真实目录。
            return find_meme_file(webui, filename, meme_id)

        def forget(filename, rel_path):
            # 清理原会话媒体缓存。
            forget_meme_file(webui, filename, rel_path)

        def all_ids():
            # 持写门期间分页读取全部身份，包括不显示的旧记录。
            ids = []
            while True:
                rows = self.db.get_all(offset=len(ids), limit=1000)
                ids.extend(row["id"] for row in rows)
                if len(rows) < 1000:
                    return ids

        files = MediaDeletion(lambda: self.assets.thumbnail_dir, forget)
        journal = DeleteJournal(
            self.assets,
            self.db,
            self.build_manifest,
            files.cleanup,
            self._delete_cleanup.submit,
        )
        deletion = DeleteMedia(
            catalog,
            self.remote_mutations,
            journal,
            all_ids,
            self.build_manifest,
            lambda: _webview_adapter(webui).evaluate_main(
                "refreshMemes();refreshTags();refreshCollections();"
            ),
            files.clear,
        )
        actions = MediaActions(
            catalog,
            self.config,
            locate,
            {
                1: clipboard.convert_image_mode_1,
                2: clipboard.convert_image_mode_2,
                3: clipboard.convert_image_mode_3,
            },
            clipboard.copy_image_to_clipboard,
            native_drag.start_native_drag,
            webui.schedule_hide,
        )
        return MediaController(catalog, locate, actions, deletion)

    def __init__(self, root=None, worker_runtime_root=None):
        root = Path(root) if root is not None else None
        self._worker_runtime_root = worker_runtime_root
        config_path = root / "config.json" if root else None
        data_dir = root / "data" if root else None
        self.config = Config(config_path, data_dir)
        self.remote_mutations = LibraryWriteGate(self.config.data_dir)
        try:
            self._initialize_components()
        except BaseException:
            self.remote_mutations.close()
            raise

    def _initialize_components(self):
        self.fetch_policy = FetchPolicy()
        from ohmymeme.adapters.network.releases import ReleaseClient, default_asset_name
        from ohmymeme.adapters.platform.update_installer import run_installer
        from ohmymeme.application.update.service import UpdateService

        releases = ReleaseClient()
        self.updates = UpdateService(
            releases.check_latest, releases.download, run_installer, default_asset_name
        )
        cache_root = self.config.cache_dir
        self.recovery = StorageRecovery(self.config.data_dir, cache_root)
        self.recovery.recover_before_database(cache_root)
        self.db = MemeDB(self.config.db_path)
        self.assets = AssetPaths(self.config.data_dir, cache_root)
        self._closed = False
        self._closing = False
        self._close_resources = None
        self._last_shutdown = None
        self._close_lock = threading.Lock()
        self.operations = OperationCoordinator(self._retry_shutdown)
        self.animation_index = AnimationIndex(
            self.db,
            self.assets,
            inspect_animation,
            media_file_version,
            self.operations,
            self.remote_mutations,
        )
        self._manifest_lock = threading.RLock()
        from concurrent.futures import ThreadPoolExecutor

        self._delete_cleanup = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="delete-cleanup"
        )
        from ohmymeme.adapters.filesystem.delete_journal import DeleteJournal
        from ohmymeme.adapters.filesystem.media_deletion import MediaDeletion

        with self.remote_mutations.mutation("library.delete_recovery"):
            cleanup = MediaDeletion(lambda: self.assets.thumbnail_dir, lambda *_: None)
            journal = DeleteJournal(
                self.assets,
                self.db,
                self.build_manifest,
                cleanup.cleanup,
                self._delete_cleanup.submit,
            )
            journal.resume_cleanup()
            journal.recover()
        self.events = EventStore(
            self.db, self._event_subscribers, eligible=self._event_eligible
        )
        self.create_import_service().recover()
        self.events.recover_interrupted_sync()
        self.pull_commit = PullCommitService(
            self.assets,
            self._apply_pull_projection,
            self._write_manifest_projection,
            self._rebuild_pull_manifest,
            self._pull_metadata_committed,
            previous_location=self.db.get_by_filename,
        )
        self.pull_commit.recover()
        self.resource_locator = ResourceLocator.for_runtime(self.config.data_dir)
        folder_mover = FolderMover(self.assets, self.db, cleanup.cleanup)
        self.catalog = LibraryService(
            self.config,
            MemeDbLibraryPort(self.db),
            self.build_manifest,
            is_animated=AnimationHeader(self.assets),
            mutation_coordinator=self.remote_mutations,
            folder_mover=folder_mover,
            publish_membership_manifest=lambda: self.build_manifest(prune_empty=False),
        )
        self.folders = FolderSyncService(
            self.config,
            FolderPersistence(self.db),
            FolderScanner(),
            self.build_manifest,
            assets=self.assets,
            mutation_coordinator=self.remote_mutations,
            import_service_factory=self.create_import_service,
            decode_stego=decode_stego,
            converge_names=lambda _root: converge_duplicate_names(
                self.db, folder_mover
            ),
            invalidate_animation=self.animation_index.invalidate_changed,
        )
        self.settings = Settings(self.config, is_auto_start_enabled, set_auto_start)
        self.sync = SyncService(
            self.config,
            self.db,
            self.build_manifest,
            self._write_manifest_data,
            self.remote_mutations,
            self.pull_commit,
            self.assets.locate,
        )
        self.backups = BackupService(
            self.config,
            self.db,
            self.build_manifest,
            self.remote_mutations,
            self.operations,
            BackupArchive(),
        )
        from ohmymeme.adapters.filesystem.plugin_workspace import (
            FilesystemPluginWorkspaces,
        )
        from ohmymeme.adapters.plugins.service_files import PluginFiles

        repositories = PluginRepositoryStore(self.config.data_dir)

        # 仓库索引和 Release 元数据共用凭据与限流窗口。
        def github_source(data_dir, *, target_tags, packages):
            scope = repositories.access_scope()
            return GithubSource(
                data_dir,
                target_tags=target_tags,
                packages=packages,
                token_provider=lambda: repositories.token_for(scope),
                on_rate_limit=lambda retry_at: repositories.rate_limited(
                    scope, retry_at
                ),
            )

        self.extensions = ExtensionHost(
            self.config,
            self.operations,
            self.create_import_sink,
            github_source_factory=github_source,
            repository_store=repositories,
            validate_payload=payload_digest,
            packages=PackageStore(self.config.data_dir),
            settings=PluginSettingsStore(self.config.data_dir),
            permissions=PermissionStore(self.config.data_dir),
            storage_factory=StorageService,
            workspace_factory=FilesystemPluginWorkspaces(self.config.data_dir),
            service_files=PluginFiles(),
        )
        self.path_grants = PathGrantStore(self.config.data_dir)
        self.extensions.bind_path_grants(self.path_grants)
        self.extensions.settings.bind_path_grant_validator(self._validate_path_grant)
        self.extensions.bind_event_store(self.events)
        self.commands = CommandRegistry(
            self.extensions.command_snapshot,
            self.extensions.authorize_command,
            self.extensions.invoke_command_target,
            enabled=self.config.get("experimental_commands", False) is True,
        )
        self.extensions.bind_command_registry(self.commands)
        self.extensions.bind_confirm_permissions(self._confirm_plugin_permissions)
        self.extensions.bind_user_gesture_check(self._confirm_plugin_interaction)
        self.extensions.services.bind_library(
            self._extension_snapshot,
            self._extension_export_file,
            self._extension_apply_metadata,
            self._extension_describe,
            query=self.db.query_memes_metadata,
            export_preview=self._extension_export_preview,
            patch_metadata=self._extension_patch_metadata,
        )
        runtime = IsolatedRuntime(
            (
                self._worker_runtime_root
                if self._worker_runtime_root is not None
                else self.resource_locator.worker_runtime_dir
            ),
            self.config.data_dir / "plugin-environments",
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
        runtime.recover_environments()
        self.sync.bind_extensions(self.extensions)
        self.sync.bind_events(self.events)
        from ohmymeme.adapters.sqlite.triggers import TriggerState

        self.automation = Automation(
            TriggerState(self.db), self.events, self.extensions
        )
        self.recovery.finish_manifest(self.build_manifest)

    # 安装授权复用宿主通用原生确认通道。
    def _confirm_plugin_permissions(self, plugin_id, permissions, name, version):
        # 只有宿主绑定的原生对话框能批准，插件传入 approved 不参与此流程。
        return self.extensions.services.confirm_install(
            plugin_id,
            permissions,
            name,
            version,
            self.extensions.installer.installed_record(plugin_id) is not None,
        )

    def _confirm_plugin_interaction(self, plugin_id, action_id):
        # 窗口不可用或用户未批准时拒绝，插件不能传入批准标志。
        try:
            return (
                self.extensions.services.confirm(
                    "确认执行插件操作", f"要执行 {plugin_id} 的 {action_id} 操作吗？"
                )
                is True
            )
        except (RuntimeError, OSError):
            return False

    def bind_desktop_clipboard(self):
        # 仅绑定 pyperclip 已选定的可用后端，不使用字符串拼接命令回退。
        with self._close_lock:
            self.extensions.bind_clipboard(None)
            if self._closed or self._closing:
                return
        try:
            from ohmymeme.adapters.platform import clipboard

            if not clipboard.HAS_PYPERCLIP:
                return
            copy_text, _ = clipboard.pyperclip.determine_clipboard()
            if not copy_text or not callable(copy_text):
                return
            if getattr(copy_text, "__name__", "") in ("copy_osx_pbcopy", "copy_wsl"):
                program = (
                    "pbcopy" if copy_text.__name__ == "copy_osx_pbcopy" else "clip.exe"
                )
                if shutil.which(program) is None:
                    return
        except Exception:
            return

        def copy_to_clipboard(text):
            try:
                copy_text(text)
                return {"ok": True}
            except Exception:
                return {"ok": False}

        with self._close_lock:
            if not self._closed and not self._closing:
                self.extensions.bind_clipboard(copy_to_clipboard)

    def unbind_desktop_clipboard(self):
        self.extensions.bind_clipboard(None)

    def _bind_tray_notification(self, notify):
        # 仅托盘完成平台就绪后公布通知能力。
        with self._close_lock:
            if notify is None or self._closed or self._closing:
                self.extensions.bind_notify(None)
            else:
                self.extensions.bind_notify(
                    lambda title, message: {"ok": notify(title, message) is True}
                )

    # 字段声明只能来自宿主加载的活动描述符，不信任调用方提供的 schema。
    def _validate_path_grant(self, plugin_id, field, declaration, grant_id):
        spec, _, descriptor = self.extensions.descriptor(plugin_id)
        schema = descriptor["settings"]["schema"]
        if not isinstance(declaration, dict):
            raise ValueError("path_grant_setting_invalid")
        self.path_grants.setting_declaration(
            schema, field, declaration.get("kind"), declaration.get("mode")
        )
        self.path_grants.validate_setting(
            plugin_id, spec["active"], field, declaration, grant_id
        )

    # 收件人资格只由宿主当前声明与授权确定。
    def _event_subscribers(self, topic):
        # 启动恢复早于插件目录装配，不为恢复生成新的订阅者。
        extensions = getattr(self, "extensions", None)
        return [] if extensions is None else extensions.event_subscribers(topic)

    # 投递前再次校验当前资格，不将入队时的授权当作永久授权。
    def _event_eligible(self, plugin_id, topic):
        return plugin_id in self._event_subscribers(topic)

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

    # 切根与原图变更期间不允许读取不一致的预览。
    def _extension_export_preview(
        self, meme_id, destination, max_edge, fmt, animated_grid
    ):
        with self.assets.storage_switch_lock:
            with self.remote_mutations.mutation("extension.library.export_preview"):
                row = self.db.get_by_id(meme_id)
                if not row or row.get("stego_of_hash"):
                    raise ValueError("asset_missing")
                source = self.assets.resolve(row["filename"], row["rel_path"])
                if not source.is_file():
                    raise ValueError("asset_missing")
                if source.stat().st_size > 64 * 1024 * 1024:
                    raise ValueError("asset_too_large")
                return render_preview(
                    source,
                    destination,
                    max_edge=max_edge,
                    fmt=fmt,
                    animated_grid=animated_grid,
                )

    # 描述和标签仅保存在本机，只有改名影响同步清单。
    def _extension_patch_metadata(self, items):
        with self.remote_mutations.mutation(
            "extension.library.patch_metadata"
        ) as lease:
            published = False

            # 同一连接读取待提交名称，发布失败由写事务回滚整批。
            def publish():
                nonlocal published
                self.build_manifest(prune_empty=False)
                published = True

            with self._manifest_lock:
                try:
                    results, _ = self.db.patch_memes_metadata(items, on_rename=publish)
                except Exception:
                    # 发布后 SQLite 提交失败，按已回滚的数据库重新生成清单。
                    if published:
                        self.build_manifest(prune_empty=False)
                    raise
            lease.commit()
            return {"results": results}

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
            self.db.apply_remote_metadata(projection.to_data())
            self.build_manifest()
            lease.commit()

    def rebind_storage(self, lease):
        # 已持 mutation 的调用方原位发布新根；不重新 admission。
        self.remote_mutations.validate_lease(lease)
        cache_root = self.config.cache_dir
        changed = self.assets.cache_dir != cache_root
        self.assets.rebind_cache(cache_root)
        if changed:
            import logging
            import sqlite3

            try:
                self.db.invalidate_animation_rows()
            except sqlite3.Error:
                logging.getLogger(__name__).warning(
                    "存储目录已切换，待下次重扫复核动画标记", exc_info=True
                )

    def build_manifest(self, *, prune_empty=True) -> None:
        # 串行化本实例的数据库投影与发布，保持导入和恢复立即提交
        with self._manifest_lock:
            assets = AssetPaths(self.config.data_dir, self.config.cache_dir)
            manifest.build(
                self.db,
                ManifestFiles(assets, atomic_json_write),
                prune_empty=prune_empty,
            )

    def _apply_pull_projection(self, projection):
        self.db.apply_remote_pull_metadata(projection.to_data())

    def _write_manifest_projection(self, _projection):
        # 拉取只更新远端覆盖的记录，本地保留项同样进入索引。
        self._rebuild_pull_manifest()

    def _rebuild_pull_manifest(self):
        # 发布索引时避免引入第二次数据库写事务。
        self.build_manifest(prune_empty=False)

    def _write_manifest_data(self, data: dict) -> None:
        # 与重建共用可重入发布锁，不重进远端变更协调器
        with self._manifest_lock:
            assets = AssetPaths(self.config.data_dir, self.config.cache_dir)
            manifest.write(data, ManifestFiles(assets, atomic_json_write))

    def _pull_metadata_committed(self, record):
        # 与运行期 pull 共用完整状态期望，旧 basename 行不构成提交证据
        return metadata_matches(self.db, record)

    def decode_desktop_stego(self, data):
        # 桌面导入复用媒体适配器的容错解码。
        from ohmymeme.adapters.media.import_decoder import decode_desktop_stego

        return decode_desktop_stego(data)

    def create_webui(self, update_debug=False, silent_start=False):
        from ohmymeme.adapters.platform.system import configure_webview_gpu

        configure_webview_gpu()
        from ohmymeme.presentation.desktop.window_manager import WebUI

        webui = WebUI(self, update_debug, silent_start)
        return webui

    def create_import_service(self, decode_stego=None):
        return ImageImportService(
            ImportMetadata(self.db, self.events),
            ImportFiles(self.assets),
            self.build_manifest,
            (
                ImportDecoder(decode_stego)
                if decode_stego is not None
                else ImportDecoder()
            ),
            self.remote_mutations,
        )

    def create_import_sink(self, decode_stego=None):
        return HostImportSink(self.create_import_service(decode_stego))

    def create_hotkey(self):
        return GlobalHotkey(log_dir=self.config.data_dir)

    def create_folder_watch(self, job):
        # 仅组合根选择文件系统监听适配器。
        from ohmymeme.adapters.platform.fs_watch import create_fs_watcher
        from ohmymeme.application.library.watch import FolderWatch

        return FolderWatch(self.assets.cache_dir, job, create_fs_watcher)

    # 应用 run 显式启动；构造对象图不会运行自动化。
    def start_automation(self):
        self.automation.start()

    def create_tray(self, on_show, on_quit, source_mode):
        return TrayManager(
            on_show=on_show,
            on_quit=on_quit,
            source_mode=source_mode,
            on_notify_ready=self._bind_tray_notification,
        )

    def close(self, hotkey=None, tray=None, webui=None, lifecycle=None):
        with self._close_lock:
            if self._closed:
                return self._last_shutdown
            if not self._closing:
                self._closing = True
                self.extensions.bind_notify(None)
                self.extensions.bind_clipboard(None)
                self.extensions.bind_user_gesture_check(None)
                self.extensions.services.bind_dialog(None)
                self._close_resources = (hotkey, tray, webui, lifecycle)
        return self._drain_close()

    def _retry_shutdown(self):
        with self._close_lock:
            if not self._closing or self._closed:
                return
        self._drain_close()

    def _drain_close(self):
        self.automation.request_stop()
        report = self.operations.shutdown()
        automation_drained = self.automation.join(timeout=2)
        updates_drained = self.updates.shutdown(timeout=2)
        if (
            not automation_drained or not updates_drained
        ) and not report.shutdown_blocked:
            report = replace(report, shutdown_blocked=True)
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
        self._delete_cleanup.shutdown()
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
