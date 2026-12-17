import json
import logging
import sys
import threading

from .floating_focus import FloatingFocus
from .floating_layout import FLOATING_MIN_SIZE, FLOATING_SIZE, FloatingLayout

logger = logging.getLogger(__name__)
_MAX_SAFE_INTEGER = 2**53 - 1


def _notify(window, name, detail=None):
    # 通知只携带宿主生成的事件名、数字和布尔值。
    if window is None or not window.events.loaded.is_set():
        return
    try:
        window.run_js(
            f"window.dispatchEvent(new CustomEvent('{name}',"
            f"{{detail:{json.dumps(detail)}}}))"
        )
    except Exception:
        logger.debug("窗口已无法接收 %s", name, exc_info=True)


def _group_state(fixed, counts, last):
    # 校验分组身份和使用次数，确保能在 JavaScript 中精确表示。
    if not isinstance(fixed, list) or len(fixed) > 1000:
        return None
    if not all(type(cid) is int and 0 < cid <= _MAX_SAFE_INTEGER for cid in fixed):
        return None
    if not isinstance(counts, dict):
        return None
    for key, count in counts.items():
        if not (
            isinstance(key, str)
            and len(key) <= 16
            and key.isascii()
            and key.isdecimal()
            and not key.startswith("0")
            and int(key) <= _MAX_SAFE_INTEGER
            and type(count) is int
            and 0 < count <= _MAX_SAFE_INTEGER
        ):
            return None
    if last is not None and (
        type(last) is not int or not (last in (-3, -2) or 0 < last <= _MAX_SAFE_INTEGER)
    ):
        return None
    return {"fixed": fixed, "counts": counts, "last": last}


class FloatingApi:
    def __init__(self, panel):
        # 此窗口只暴露选择表情所需的调用。
        self._panel = panel

    def floating_init(self):
        # 在查询前捕获会话，慢查询不能获得下一次呼出的操作权限。
        panel = self._panel
        with panel.lock:
            saved = panel.cfg.get("floating_groups")
            groups = None
            if isinstance(saved, dict):
                groups = _group_state(
                    saved.get("fixed"), saved.get("counts", {}), saved.get("last")
                )
                if groups is not None and "last" not in saved:
                    del groups["last"]
            result = {
                "group_state": groups or {"fixed": [], "counts": {}},
                "session": panel.session,
                "visible": panel.visible,
                "pinned": panel.pinned,
                "windows": sys.platform == "win32",
                "settings": {
                    key: panel.cfg.get(key)
                    for key in (
                        "floating_action",
                        "floating_default",
                        "floating_remember_group",
                        "floating_size",
                        "floating_bar",
                        "floating_preview",
                        "floating_delay",
                        "floating_animation",
                    )
                },
            }
        result["groups"] = (
            panel.owner._library.picker_groups() if result["visible"] else []
        )
        return result

    def floating_save_groups(self, session, fixed, counts, last):
        # 成功使用可能先收起面板，当前会话仍可保存偏好。
        groups = _group_state(fixed, counts, last)
        panel = self._panel
        with panel.lock:
            if (
                type(session) is not int
                or session <= 0
                or session != panel.session
                or panel._stopped
                or groups is None
            ):
                return False
            if panel.cfg.get("floating_groups") != groups:
                panel.cfg.save_patch({"floating_groups": groups})
            return True

    def floating_search(self, keyword, collection_id, offset, limit):
        # 最近使用也按名称和标签过滤，限制单页读取量。
        if (
            not isinstance(keyword, str)
            or len(keyword) > 1024
            or (collection_id is not None and type(collection_id) is not int)
            or type(offset) is not int
            or not 0 <= offset < 2**31
            or type(limit) is not int
            or not 1 <= limit <= 200
        ):
            raise ValueError("invalid_picker_query")
        catalog = self._panel.owner._library
        args = (keyword, [], collection_id)
        rows = catalog.search_memes(*args, offset, limit, options={})
        return {
            "items": [
                {
                    "id": row["id"],
                    "filename": row["filename"],
                    "original_name": row["name"],
                    "favorited": row["favorited"],
                    "is_animated": row["is_animated"],
                }
                for row in rows
            ],
            "total": catalog.count_memes(*args, options={}),
        }

    def floating_memberships(self, meme_id):
        # 无效身份不查询数据库。
        if type(meme_id) is not int or meme_id <= 0:
            return []
        return self._panel.owner._library.picker_memberships(meme_id)

    def floating_action(self, session, action, meme_id=0, value=0):
        # 只有当前显示会话可以操作剪贴板或请求发送。
        if (
            type(session) is not int
            or not isinstance(action, str)
            or type(meme_id) is not int
            or meme_id < 0
            or type(value) is not int
        ):
            return "failed"
        try:
            return self._panel.action(session, action, meme_id, value)
        except Exception:
            logger.exception("悬浮窗操作失败")
            return "failed"


class FloatingWindow:
    def __init__(self, webui):
        # 只创建控制器，首次呼出才创建原生窗口。
        self.owner = webui
        self.cfg = webui._cfg
        self.lock = threading.RLock()
        self._using = threading.Lock()
        self._watch_stop = threading.Event()
        self.layout = FloatingLayout(self.cfg)
        self.focus = FloatingFocus()
        self.window = None
        self.session = 0
        self.visible = self.pinned = self._stopped = False

    def _create(self):
        # 复用主窗口的本机服务与构建产物，独立绑定最小接口。
        import webview

        window = webview.create_window(
            "OhMyMeme · 表情选择",
            f"http://127.0.0.1:{self.owner._port}/?window=floating",
            js_api=FloatingApi(self),
            width=FLOATING_SIZE[0],
            height=FLOATING_SIZE[1],
            min_size=FLOATING_MIN_SIZE,
            hidden=True,
            focus=sys.platform != "win32",
            frameless=True,
            shadow=sys.platform != "win32",
            easy_drag=False,
            on_top=self.cfg.get("floating_topmost", True),
            background_color="#111111",
        )
        if window is None:
            raise RuntimeError("floating_window_unavailable")
        window.events.closing += self._closing
        return window

    def _closing(self):
        # Alt+F4 收起选择器，不退出图库；退出期间放行原生销毁。
        if self._stopped:
            return True
        threading.Thread(target=self._hide, args=(self.session,), daemon=True).start()
        return False

    def toggle(self):
        # 热键消费者串行调用；先捕获目标，再创建任何原生控件。
        with self.lock:
            if self._stopped:
                return
            if self.visible:
                self._hide(self.session)
                return
            self.session += 1
            self.focus.capture()
            if self.window is None:
                self.window = self._create()
            self.layout.prepare(self.window)
            self.visible = True
            try:
                topmost = self.cfg.get("floating_topmost", True)
                if not self.focus.show(self.window, topmost=topmost):
                    raise RuntimeError("floating_window_show_failed")
            except Exception:
                self._hide(self.session)
                raise
            _notify(self.window, "floating-show")
            self._watch_stop = threading.Event()
            threading.Thread(
                target=self._watch,
                args=(self.session, self._watch_stop),
                daemon=True,
            ).start()

    def _watch(self, session, stop):
        # 无激活窗口不能依赖 blur 判断外部点击。
        while not stop.wait(0.05):
            if self.pinned or not self.cfg.get("floating_hide_outside", True):
                continue
            if self.layout.outside(self.window) and not self._using.locked():
                self._hide(session, automatic=True)

    def _hide(self, session, automatic=False):
        # 过期的鼠标事件与拖拽回执不能关闭新会话。
        with self.lock:
            if (
                not self.visible
                or self.session != session
                or (automatic and self.pinned)
            ):
                return
            self.visible = False
            self._watch_stop.set()
            self.focus.clear()
            self.layout.preview(self.window, None)
            _notify(self.window, "floating-hide")
            try:
                self.layout.save(self.window)
            except Exception:
                logger.warning("未能保存悬浮窗位置", exc_info=True)
            self.window.hide()

    def refresh(self):
        # 隐藏期间无需更新，重新打开时从图库读取。
        if self.visible:
            _notify(self.window, "floating-refresh")

    def settings_changed(self):
        # 立即更新可见窗口的外观和行为。
        with self.lock:
            if self.visible:
                self.layout.preview(self.window, None)
                self.layout.prepare(self.window)
                self.refresh()

    def stop(self):
        # 先撤销发送资格和预览，再销毁附属窗体。
        with self.lock:
            if self._stopped:
                return
            self._stopped = True
            try:
                self._hide(self.session)
            except Exception:
                logger.debug("退出时悬浮窗已不可见", exc_info=True)
            window, self.window = self.window, None
        try:
            self.layout.stop()
        finally:
            if window is not None:
                window.destroy()

    def action(self, session, action, meme_id, value):
        # 小动作在会话锁内完成，耗时复制和拖拽单独串行。
        with self.lock:
            if not self.visible or self.session != session:
                return "failed"
            mode = None
            if action in ("default", "copy", "paste", "send", "drag"):
                mode = (
                    self.cfg.get("floating_action", "paste")
                    if action == "default"
                    else action
                )
                if mode not in ("copy", "paste", "send", "drag"):
                    return "failed"
                if mode in ("paste", "send") and sys.platform != "win32":
                    mode = "copy"
                if not meme_id or not self._using.acquire(blocking=False):
                    return "failed"
            elif action == "hide":
                self._hide(session)
            elif action == "main":
                self._hide(session)
                self.owner.show_gallery(meme_id)
            elif action == "pin":
                self.pinned = value == 1
            elif action == "focus":
                if not self.focus.activate(self.window):
                    return "failed"
            elif action == "preview":
                path = None
                if meme_id and self.cfg.get("floating_preview", True):
                    path = self.owner._api._media.get_meme_path(meme_id)
                self.layout.preview(self.window, path or None)
            elif action in ("move", "resize"):
                return "ok" if self.layout.gesture(self.window, action) else "failed"
            elif not meme_id:
                return "failed"
            elif action == "favorite":
                favorite = self.owner._library.toggle_favorite(meme_id)
                _notify(
                    self.owner._window,
                    "floating-change",
                    {"id": meme_id, "favorited": favorite},
                )
            else:
                return "failed"
            if mode is None:
                return "ok"
        try:
            return self._use(session, mode, meme_id, action == "send" and value == 1)
        finally:
            self._using.release()

    def _use(self, session, mode, meme_id, wait_ctrl):
        # 拖拽使用选择器自己的原生句柄。复制期间允许热键撤销本次发送。
        media = self.owner._api._media
        if mode == "drag":
            path = media.get_meme_path(meme_id)
            if not path:
                return "failed"
            with self.lock:
                if not self.visible or session != self.session:
                    return "failed"
                window = self.window
                cancelled = self._watch_stop
            _notify(self.owner._window, "floating-drag", True)

            def can_start():
                # WinForms 委托不能等待正在隐藏窗体的线程锁。
                return not cancelled.is_set()

            try:
                if not can_start() or not self.owner._container.drag_from_window(
                    path, window, can_start
                ):
                    return "failed"
            finally:
                _notify(self.owner._window, "floating-drag", False)
        elif mode in ("copy", "paste", "send"):
            if not media.copy_meme(meme_id).get("ok"):
                return "failed"
        else:
            return "failed"
        with self.lock:
            if not self.visible or self.session != session:
                if mode != "drag":
                    _notify(self.owner._window, "floating-change", {"id": meme_id})
                return "ok" if mode == "drag" else "copied"
            keep = self.pinned or self.cfg.get("disable_auto_hide", False)
            delivered = mode not in ("paste", "send") or self.focus.deliver(
                self.window, send=mode == "send", keep=keep, wait_ctrl=wait_ctrl
            )
            if mode != "drag":
                _notify(self.owner._window, "floating-change", {"id": meme_id})
            if not delivered:
                return "copied"
            if delivered == "pasted":
                return "pasted"
            if not keep:
                self._hide(session, automatic=True)
            return "ok"
