"""桌面 CLI 与平台能力的组合入口。"""

import argparse
import logging
import os
import signal
import sys

from ohmymeme import __app_name__
from ohmymeme.adapters.platform.single_instance import acquire_single_instance
from ohmymeme.adapters.platform.system import (
    _startup_folder_path,
    is_auto_start_enabled,
)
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


def main():
    """保留既有 CLI flags 的包入口。"""
    parser = argparse.ArgumentParser(description="OhMyMeme")
    parser.add_argument("--debug-update", action="store_true", dest="update_debug")
    parser.add_argument("--silent", action="store_true", dest="silent")
    parser.add_argument("--debug-startup", action="store_true", dest="startup_debug")
    parser.add_argument("--debug", action="store_true", dest="debug")
    args, _ = parser.parse_known_args()
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if args.debug else logging.INFO)
    console.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
    root.addHandler(console)
    _exit_if_another_instance()
    if args.startup_debug:
        logger.info("Startup folder: %s", _startup_folder_path())
        logger.info("is_auto_start_enabled() == %s", is_auto_start_enabled())
    if os.name != "nt":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    app = None
    try:
        app = compose_app(args)
        app.run()
    except Exception:
        logger.exception("启动失败")
        if app is not None:
            app.shutdown()
        sys.exit(1)
