"""桌面应用启动编排。"""

import logging
import platform
import sys
import threading

from ohmymeme import __app_name__, __version__
from ohmymeme.adapters.filesystem.sync_temp import cleanup_stale_temp_files
from ohmymeme.adapters.platform.system import (
    is_auto_start_enabled,
    set_auto_start,
)
from ohmymeme.adapters.platform.vite_build import ensure_vue_frontend
from ohmymeme.application.lifecycle import LifecycleResources, LifecycleService
from ohmymeme.composition.container import Container
from ohmymeme.ports.desktop import DesktopFactoryPort, LifecycleOwnerPort

logger = logging.getLogger(__name__)


class OhMyMemeApp:
    """桌面应用生命周期协调器。"""

    def __init__(self, container, frontend_builder):
        self._container = container
        self._frontend_builder = frontend_builder
        self._factory: DesktopFactoryPort = container
        self._cfg = self._container.config
        self._db = self._container.db
        self._tray = None
        self._hotkey = None
        self._webui = None
        self._lifecycle = None
        self._lifecycle_lock = threading.Lock()
        self._running = False
        self._hotkey_str = self._cfg.get("hotkey", "Ctrl+Alt+N")

    def run(self):
        self._running = True
        try:
            self._frontend_builder()
            cleanup_stale_temp_files(self._cfg.data_dir)
            self._webui = self._factory.create_webui(
                getattr(self, "_update_debug", False),
                getattr(self, "_silent_start", False),
            )
            self._webui.set_on_hotkey_change(self._on_hotkey_change)
            self._register_hotkey()
            if platform.system() not in ("Linux", "Darwin"):
                self._tray = self._factory.create_tray(
                    self._on_tray_show,
                    self._on_quit,
                    not getattr(sys, "frozen", False),
                )
                self._tray.start()
            if getattr(sys, "frozen", False) and is_auto_start_enabled():
                self._cfg.set("auto_start", True)
            if getattr(sys, "frozen", False) and self._cfg.get("auto_start", False):
                set_auto_start(True)
            logger.info("%s v%s 已启动", __app_name__, __version__)
            self._lifecycle_service().mark_running()
            start_automation = getattr(self._container, "start_automation", None)
            if start_automation is not None:
                start_automation()
            self._webui.start()
        except Exception:
            self._lifecycle_service().mark_failed()
            raise
        finally:
            self.shutdown()

    def _register_hotkey(self):
        # 先登记唯一监听资源，随后启动后台监听。
        try:
            with self._lifecycle_lock:
                if not self._running or self._hotkey is not None:
                    return
                self._hotkey = self._factory.create_hotkey()
            self._hotkey.register(self._hotkey_str, self._on_hotkey)
        except Exception:
            logger.warning("快捷键注册失败")

    def _on_hotkey(self):
        if self._running and self._webui:
            self._webui.request_hotkey_toggle()

    def _on_tray_show(self):
        if self._running and self._webui:
            self._webui.request_tray_toggle()

    def _on_hotkey_change(self, new_hotkey, persist):
        # 只更新由生命周期持有的实例。
        if not self._running or self._hotkey is None or self._webui is None:
            return False
        return self._hotkey.change(
            new_hotkey,
            persist,
            on_commit=self._webui.discard_pending_hotkey_toggle,
        )

    def _on_quit(self):
        self.shutdown()

    def _lifecycle_service(self):
        with self._lifecycle_lock:
            if self._lifecycle is None:
                owner: LifecycleOwnerPort = self._container
                self._lifecycle = LifecycleService(
                    LifecycleResources(
                        self._hotkey,
                        self._tray,
                        self._webui,
                        owner.db,
                        owner.config,
                    )
                )
            return self._lifecycle

    def shutdown(self):
        self._running = False
        closer = getattr(self._container, "close", None)
        if closer is None:
            return self._lifecycle_service().close()
        return closer(
            self._hotkey,
            self._tray,
            self._webui,
            self._lifecycle_service(),
        )


def compose_app(
    args=None, container_factory=Container, frontend_builder=ensure_vue_frontend
):
    """Construct the only desktop object graph used by the package entrypoint."""
    container = container_factory()
    try:
        app = OhMyMemeApp(container, frontend_builder)
    except Exception:
        owner: LifecycleOwnerPort = container
        LifecycleService(
            LifecycleResources(None, None, None, owner.db, owner.config)
        ).close()
        raise
    if args is not None:
        app._update_debug = args.update_debug
        app._silent_start = args.silent
    return app
