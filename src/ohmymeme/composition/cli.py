"""桌面 CLI 与平台能力的组合入口。"""

import argparse
import logging
import os
import signal
import sys

from ohmymeme import __app_name__, __version__
from ohmymeme.adapters.config_store import _get_data_dir
from ohmymeme.adapters.platform.single_instance import acquire_single_instance
from ohmymeme.adapters.platform.system import (
    _startup_folder_path,
    configure_windows_dpi,
    confirm_library_upgrade,
    is_auto_start_enabled,
    show_library_upgrade_failure,
)
from ohmymeme.adapters.sqlite.ownership import DatabaseLease
from ohmymeme.adapters.sqlite.repository import SqliteMemeRepository
from ohmymeme.adapters.sqlite.schema import UnknownDatabaseSchema
from ohmymeme.composition.app import compose_app

logger = logging.getLogger(__name__)


def _notify_already_running():
    # Windows 使用原生提示，其余平台记录日志。
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None, "OhMyMeme 已在运行", __app_name__, 0x40
            )
            return
        except Exception:
            pass
    logger.warning("OhMyMeme 已在运行")


def _exit_if_another_instance():
    # 单实例检查必须先于创建桌面对象图。
    if acquire_single_instance():
        return
    _notify_already_running()
    sys.exit(0)


def _upgrade_library_if_needed(data_dir):
    # 在装配前确认，避免启动期的恢复流程提前修改旧库或缓存。
    database_path = data_dir.resolve() / "memes.db"
    repository = SqliteMemeRepository(database_path)
    if database_path.exists():
        with DatabaseLease(database_path):
            needs_migration = repository.needs_legacy_migration()
    else:
        needs_migration = repository.needs_legacy_migration()
    if not needs_migration:
        return

    answer = confirm_library_upgrade()
    if answer is None:
        logger.error("图库需要升级，请在桌面会话或交互式终端中确认后继续。")
        sys.exit(1)
    if answer is False:
        sys.exit(0)

    from ohmymeme.adapters.sqlite.legacy_migration import migrate_startup_library

    try:
        migrate_startup_library(database_path)
    except Exception:
        logger.exception("图库升级失败")
        show_library_upgrade_failure()
        sys.exit(1)


def main():
    """保留既有 CLI flags 的包入口。"""
    parser = argparse.ArgumentParser(description="OhMyMeme")
    parser.add_argument(
        "--version", action="store_true", help="show the version and exit"
    )
    parser.add_argument("--debug-update", action="store_true", dest="update_debug")
    parser.add_argument("--silent", action="store_true", dest="silent")
    parser.add_argument("--debug-startup", action="store_true", dest="startup_debug")
    parser.add_argument("--debug", action="store_true", dest="debug")
    args, _ = parser.parse_known_args()
    if args.version:
        if sys.stdout is not None:
            print(__version__)
        sys.exit(0)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if args.debug else logging.INFO)
    console.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
    root.addHandler(console)
    configure_windows_dpi()
    _exit_if_another_instance()
    if args.startup_debug:
        logger.info("Startup folder: %s", _startup_folder_path())
        logger.info("is_auto_start_enabled() == %s", is_auto_start_enabled())
    if os.name != "nt":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    app = None
    try:
        _upgrade_library_if_needed(_get_data_dir())
        app = compose_app(args)
        app.run()
    except Exception as error:
        if isinstance(error, UnknownDatabaseSchema):
            logger.error("启动失败，数据库无法打开：%s", error, exc_info=args.debug)
        else:
            logger.exception("启动失败")
        if app is not None:
            app.shutdown()
        sys.exit(1)
