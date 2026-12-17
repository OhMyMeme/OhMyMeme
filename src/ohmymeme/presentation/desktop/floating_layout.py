import ctypes
import logging
from concurrent.futures import Future
from ctypes import wintypes
from functools import cached_property
from io import BytesIO
from pathlib import Path
from platform import system

from PIL import Image

logger = logging.getLogger(__name__)

FLOATING_SIZE = (420, 480)
FLOATING_MIN_SIZE = (320, 340)
_POSITION_KEYS = ("floating_x", "floating_y")
_SIZE_KEYS = ("floating_width", "floating_height")
_MOUSE_KEYS = (0x01, 0x02, 0x04, 0x05, 0x06)
_PREVIEW_SIZE = 240
_GWL_STYLE = -16
_WS_THICKFRAME = 0x00040000
_SWP_NOZORDER_NOACTIVATE = 0x0004 | 0x0010
_SWP_FRAMECHANGED = 0x0020


class _MonitorInfo(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD),
        ("screen", wintypes.RECT),
        ("work", wintypes.RECT),
        ("flags", wintypes.DWORD),
    )


def _rect(rect):
    # Convert a Win32 rectangle to desktop coordinates.
    return rect.left, rect.top, rect.right, rect.bottom


def _place(anchor, work, size, follow=False, gap=0):
    # Flip around the pointer, then clamp to the selected monitor's work area.
    x, y = anchor
    left, top, right, bottom = work
    width, height = size
    if follow:
        x = x + gap if x + gap + width <= right else x - gap - width
        y = y + gap if y + gap + height <= bottom else y - gap - height
    return max(left, min(x, right - width)), max(top, min(y, bottom - height))


def _fit_size(size, work, scale):
    # Preserve the minimum even on exceptionally small work areas.
    minimum = tuple(round(value * scale) for value in FLOATING_MIN_SIZE)
    width = max(minimum[0], min(round(size[0] * scale), work[2] - work[0]))
    height = max(minimum[1], min(round(size[1] * scale), work[3] - work[1]))
    return width, height


def _inside(point, rect):
    # The right and bottom edges are outside a native window rectangle.
    x, y = point
    left, top, right, bottom = rect
    return left <= x < right and top <= y < bottom


def _on_form(native, callback):
    # Access WinForms controls on their owning thread without blocking that thread.
    if native is None or native.IsDisposed or not native.IsHandleCreated:
        return None
    if not native.InvokeRequired:
        return callback()

    from System import Action

    result = []
    native.Invoke(Action(lambda: result.append(callback())))
    return result[0]


def _on_gtk(callback):
    # A late GTK dispatch must not start a stale gesture after a timeout.
    from gi.repository import GLib

    if GLib.MainContext.default().is_owner():
        return callback()
    result = Future()

    def run():
        if result.set_running_or_notify_cancel():
            try:
                result.set_result(callback())
            except Exception as error:
                result.set_exception(error)
        return False

    GLib.idle_add(run)
    try:
        return result.result(timeout=0.5)
    except TimeoutError:
        result.cancel()
        return None


class _Windows:
    def __init__(self):
        # Set pointer-sized signatures before passing HWNDs and message parameters.
        self.api = ctypes.WinDLL("user32", use_last_error=True)
        hwnd, uint, integer = wintypes.HWND, wintypes.UINT, ctypes.c_int
        message = (hwnd, uint, wintypes.WPARAM, wintypes.LPARAM)
        size = ctypes.c_size_t
        subclass_proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, *message, size, size)
        controls = ctypes.WinDLL("comctl32", use_last_error=True)
        self._subclass = controls.SetWindowSubclass
        self._subclass.argtypes = (hwnd, subclass_proc, size, size)
        self._remove_subclass = controls.RemoveWindowSubclass
        self._remove_subclass.argtypes = (hwnd, subclass_proc, size)
        self._default = controls.DefSubclassProc
        self._default.argtypes = message
        self._default.restype = ctypes.c_ssize_t
        self._frame_proc = subclass_proc(self._frame_message)
        self.api.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        self.api.GetAsyncKeyState.argtypes = (integer,)
        self.api.GetAsyncKeyState.restype = ctypes.c_short
        self.api.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
        self.api.MonitorFromPoint.restype = wintypes.HMONITOR
        self.api.GetMonitorInfoW.argtypes = (
            wintypes.HMONITOR,
            ctypes.POINTER(_MonitorInfo),
        )
        self.api.GetWindowRect.argtypes = (hwnd, ctypes.POINTER(wintypes.RECT))
        self.api.IsWindowVisible.argtypes = (hwnd,)
        self.api.ShowWindow.argtypes = (hwnd, integer)
        self.api.WindowFromPoint.argtypes = (wintypes.POINT,)
        self.api.WindowFromPoint.restype = hwnd
        self.api.GetAncestor.argtypes = (hwnd, uint)
        self.api.GetAncestor.restype = hwnd
        self.api.GetWindowLongW.argtypes = (hwnd, integer)
        self.api.SetWindowLongW.argtypes = (hwnd, integer, wintypes.LONG)
        self.api.SetWindowPos.argtypes = (
            hwnd,
            hwnd,
            integer,
            integer,
            integer,
            integer,
            uint,
        )
        self.api.SetLayeredWindowAttributes.argtypes = (
            hwnd,
            wintypes.DWORD,
            wintypes.BYTE,
            wintypes.DWORD,
        )
        self.api.SendMessageW.argtypes = message
        self.api.SendMessageW.restype = ctypes.c_ssize_t

    @staticmethod
    def handle(form):
        # The native object is pywebview's BrowserForm or a WinForms preview Form.
        return form.Handle.ToInt64()

    def cursor(self):
        # Use the same Win32 desktop coordinate space as GetWindowRect.
        point = wintypes.POINT()
        if not self.api.GetCursorPos(ctypes.byref(point)):
            raise ctypes.WinError(ctypes.get_last_error())
        return point.x, point.y

    def monitor(self, point, fallback=1.0):
        # Find the nearest work area, including when a remembered screen was removed.
        monitor = self.api.MonitorFromPoint(wintypes.POINT(*point), 2)
        info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
        if not self.api.GetMonitorInfoW(monitor, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            get_dpi = ctypes.WinDLL("shcore").GetDpiForMonitor
            dpi_ptr = ctypes.POINTER(wintypes.UINT)
            get_dpi.argtypes = (wintypes.HMONITOR, ctypes.c_int, dpi_ptr, dpi_ptr)
            x, y = wintypes.UINT(), wintypes.UINT()
            if get_dpi(monitor, 0, ctypes.byref(x), ctypes.byref(y)) == 0:
                fallback = x.value / 96 or fallback
        except (AttributeError, OSError):
            pass
        return _rect(info.work), fallback

    def bounds(self, handle):
        # Read position and size in one native snapshot.
        rect = wintypes.RECT()
        if not self.api.GetWindowRect(handle, ctypes.byref(rect)):
            raise ctypes.WinError(ctypes.get_last_error())
        return _rect(rect)

    def buttons(self):
        # The high bit reports current state. The shared low bit is unreliable.
        return {key for key in _MOUSE_KEYS if self.api.GetAsyncKeyState(key) & 0x8000}

    def _frame_message(self, handle, message, wparam, lparam, subclass_id, _data):
        # Keep the whole window as client area, including during native sizing.
        if message == 0x0083:  # WM_NCCALCSIZE
            return 0
        if message == 0x0082:  # WM_NCDESTROY
            self._remove_subclass(handle, self._frame_proc, subclass_id)
        return self._default(handle, message, wparam, lparam)

    def _keep_full_client(self, handle):
        # Reinstalling the same callback and ID is safe after an HWND recreation.
        if not self._subclass(handle, self._frame_proc, 1, 0):
            raise ctypes.WinError(ctypes.get_last_error())

    def _set_style(self, handle, style):
        # A zero previous style is ambiguous unless Win32 also sets an error.
        ctypes.set_last_error(0)
        if not self.api.SetWindowLongW(handle, _GWL_STYLE, style):
            error = ctypes.get_last_error()
            if error:
                raise ctypes.WinError(error)

    def _refresh_frame(self, handle):
        # Apply cached style changes in place and without taking focus.
        flags = 0x0001 | 0x0002  # SWP_NOSIZE | SWP_NOMOVE
        flags |= _SWP_NOZORDER_NOACTIVATE | _SWP_FRAMECHANGED
        if not self.api.SetWindowPos(handle, None, 0, 0, 0, 0, flags):
            raise ctypes.WinError(ctypes.get_last_error())

    def position(self, form, pos, size, scale):
        # Apply the target monitor's physical coordinates without activation.
        from System.Drawing import Size

        handle = self.handle(form)
        self._keep_full_client(handle)
        form.MinimumSize = Size(*(round(value * scale) for value in FLOATING_MIN_SIZE))
        flags = _SWP_NOZORDER_NOACTIVATE | _SWP_FRAMECHANGED
        if not self.api.SetWindowPos(handle, None, *pos, *size, flags):
            raise ctypes.WinError(ctypes.get_last_error())
        expected = (*pos, pos[0] + size[0], pos[1] + size[1])
        if self.bounds(handle) != expected:
            # WinForms can apply a suggested rectangle during WM_DPICHANGED.
            if not self.api.SetWindowPos(handle, None, *pos, *size, flags):
                raise ctypes.WinError(ctypes.get_last_error())

    def gesture(self, form, action):
        # The no-activate panel can receive a click while another app is foreground.
        handle = self.handle(form)
        primary = 0x02 if self.api.GetSystemMetrics(23) else 0x01  # SM_SWAPBUTTON
        if not form.Visible or primary not in self.buttons():
            return False
        point = self.cursor()
        if not _inside(point, self.bounds(handle)):
            return False
        hit_window = self.api.WindowFromPoint(wintypes.POINT(*point))
        if not hit_window or self.api.GetAncestor(hit_window, 2) != handle:  # GA_ROOT
            return False
        x, y = point
        coords = (x & 0xFFFF) | ((y & 0xFFFF) << 16)
        self._keep_full_client(handle)
        if action == "move":
            self.api.ReleaseCapture()
            self.api.SendMessageW(handle, 0x00A1, 2, coords)  # HTCAPTION
            return True

        style = self.api.GetWindowLongW(handle, _GWL_STYLE)
        add_frame = not style & _WS_THICKFRAME
        if add_frame:
            # Win32 requires the sizing style, while WM_NCCALCSIZE keeps the chrome off.
            self._set_style(handle, style | _WS_THICKFRAME)
        try:
            if add_frame:
                self._refresh_frame(handle)
            self.api.ReleaseCapture()
            self.api.SendMessageW(handle, 0x00A1, 17, coords)  # HTBOTTOMRIGHT
        finally:
            if (
                add_frame
                and not form.IsDisposed
                and form.IsHandleCreated
                and self.handle(form) == handle
            ):
                current = self.api.GetWindowLongW(handle, _GWL_STYLE)
                self._set_style(handle, current & ~_WS_THICKFRAME)
                self._refresh_frame(handle)
        return True

    def show_preview(self, form, position, size):
        # A layered transparent window passes hit tests to other processes too.
        handle = self.handle(form)
        style = self.api.GetWindowLongW(handle, -20)  # GWL_EXSTYLE
        style |= 0x08000000 | 0x00080000 | 0x00000080 | 0x00000020
        ctypes.set_last_error(0)
        if not self.api.SetWindowLongW(handle, -20, style) and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())
        if not self.api.SetLayeredWindowAttributes(handle, 0, 255, 2):  # LWA_ALPHA
            raise ctypes.WinError(ctypes.get_last_error())
        # Keep the same topmost policy as the owner.
        z_order = -1 if form.Owner.TopMost else None  # HWND_TOPMOST / HWND_TOP
        if not self.api.SetWindowPos(handle, z_order, *position, *size, 0x0010):
            raise ctypes.WinError(ctypes.get_last_error())
        # SW_SHOWNA also delivers WM_SHOWWINDOW so WinForms updates visibility.
        self.api.ShowWindow(handle, 8)
        if not self.api.IsWindowVisible(handle):
            raise ctypes.WinError(ctypes.get_last_error())


class _Preview:
    def __init__(self, owner, windows, path):
        # The owner and timer share the pywebview WinForms UI thread.
        from System.Drawing import Color
        from System.Windows.Forms import (
            Form,
            FormBorderStyle,
            FormStartPosition,
            ImageLayout,
            Timer,
        )

        self.path = path
        self.form = Form()
        self.image = None
        self.timer = None
        self.bitmap = None
        self.frame = 0
        self.closed = False
        self.form.Disposed += self._disposed
        try:
            self.image = Image.open(path)
            left, top, right, bottom = windows.bounds(windows.handle(owner))
            work, scale = windows.monitor(((left + right) // 2, (top + bottom) // 2))
            edge, gap = round(_PREVIEW_SIZE * scale), round(8 * scale)
            right_space = work[2] - right - gap
            left_space = left - work[0] - gap
            use_right = (
                right_space >= min(edge, self.image.width) or right_space >= left_space
            )
            available = right_space if use_right else left_space
            if available < 1:
                raise ValueError("no space beside the floating window")
            ratio = min(
                1.0,
                min(edge, available) / self.image.width,
                min(edge, work[3] - work[1]) / self.image.height,
            )
            self.size = tuple(max(1, round(value * ratio)) for value in self.image.size)
            x = right + gap if use_right else left - gap - self.size[0]
            position = _place((x, top), work, self.size)
            self.form.FormBorderStyle = getattr(FormBorderStyle, "None")
            self.form.StartPosition = FormStartPosition.Manual
            self.form.ShowInTaskbar = False
            self.form.BackColor = Color.FromArgb(28, 28, 28)
            self.form.BackgroundImageLayout = ImageLayout.Center
            self.form.Owner = owner
            if getattr(self.image, "is_animated", False):
                self.timer = Timer()
                self.timer.Tick += self._tick
            self._render()
            windows.show_preview(self.form, position, self.size)
            if self.timer is not None:
                self.timer.Start()
        except Exception:
            self.close()
            raise

    def _render(self):
        # Decode one composited Pillow frame at a time and detach its .NET bitmap.
        from System import Array, Byte
        from System.Drawing import Bitmap
        from System.IO import MemoryStream

        self.image.seek(self.frame)
        with self.image.convert("RGBA") as frame, BytesIO() as data:
            frame.thumbnail(self.size, Image.Resampling.LANCZOS)
            frame.save(data, format="PNG")
            stream = MemoryStream(Array[Byte](data.getvalue()))
            try:
                source = Bitmap(stream)
                try:
                    bitmap = Bitmap(source)
                finally:
                    source.Dispose()
            finally:
                stream.Dispose()
        previous, self.bitmap = self.bitmap, bitmap
        try:
            self.form.BackgroundImage = bitmap
        finally:
            if previous is not None:
                previous.Dispose()
        if self.timer is not None:
            self.timer.Interval = max(20, int(self.image.info.get("duration") or 100))

    def _tick(self, _sender, _event):
        # A corrupt later frame closes the preview and releases its file and timer.
        try:
            self.frame = (self.frame + 1) % self.image.n_frames
            self._render()
        except Exception as error:
            logger.debug("animate floating preview: %s", error)
            self.close()

    def _disposed(self, _sender, _event):
        # Also run when WinForms destroys the owner before the controller stops.
        self.closed = True
        if self.timer is not None:
            self.timer.Stop()
            self.timer.Dispose()
            self.timer = None
        if self.bitmap is not None:
            self.bitmap.Dispose()
            self.bitmap = None
        if self.image is not None:
            self.image.close()
            self.image = None

    def close(self):
        # Disposing the form releases its native window and triggers resource cleanup.
        if not self.closed:
            self.form.Dispose()


class FloatingLayout:
    """Place and manage the floating panel's platform windows."""

    def __init__(self, cfg):
        # Keep the preceding mouse sample scoped to one panel display.
        self._cfg = cfg
        self._platform = system()
        self._buttons = None
        self._fixed = None
        self._preview = None
        self._preview_owner = None
        self._sample_window = None

    @cached_property
    def _windows(self):
        # Keep all Windows bindings lazy so importing is safe on other platforms.
        return _Windows()

    def _settings(self):
        # Coordinates are native desktop units; dimensions are logical pixels.
        mode = self._cfg.get("floating_position", "cursor")
        position = tuple(self._cfg.get(key, None) for key in _POSITION_KEYS)
        if not all(
            type(value) is int and -(2**31) <= value < 2**31 for value in position
        ):
            position = None
        if mode == "fixed" and self._fixed is not None:
            position = self._fixed
        size = FLOATING_SIZE
        if self._cfg.get("floating_remember_size", True):
            stored = tuple(self._cfg.get(key, None) for key in _SIZE_KEYS)
            size = tuple(
                (
                    max(minimum, value)
                    if type(value) is int and 0 < value < 2**31
                    else default
                )
                for value, minimum, default in zip(
                    stored, FLOATING_MIN_SIZE, FLOATING_SIZE
                )
            )
        opacity = self._cfg.get("floating_opacity", 100)
        opacity = max(20, min(100, opacity)) if type(opacity) is int else 100
        return mode, position, size, opacity / 100

    @staticmethod
    def _gtk_pointer(native):
        # Wayland does not provide a desktop-wide location or button state to clients.
        from gi.repository import Gdk

        screen = native.get_screen()
        display = screen.get_display()
        if "Wayland" in display.__gtype__.name:
            return None
        pointer = display.get_default_seat().get_pointer()
        _, x, y, flags = screen.get_root_window().get_device_position(pointer)
        keys = (
            Gdk.ModifierType.BUTTON1_MASK,
            Gdk.ModifierType.BUTTON2_MASK,
            Gdk.ModifierType.BUTTON3_MASK,
        )
        return (x, y), {key for key in keys if flags & key}

    def prepare(self, window):
        """Apply the layout before showing the hidden panel."""
        self.preview(window, None)
        self._buttons = None
        self._sample_window = None
        mode, position, size, opacity = self._settings()
        if mode != "fixed":
            self._fixed = None
        follows = mode == "cursor" or (mode == "remember" and position is None)
        topmost = self._cfg.get("floating_topmost", True)
        native = getattr(window, "native", None)
        try:
            if self._platform == "Windows":

                def prepare_form():
                    windows = self._windows
                    origin = windows.bounds(windows.handle(native))[:2]
                    anchor = windows.cursor() if follows else position or origin
                    work, scale = windows.monitor(
                        anchor, getattr(native, "_scale", 1.0) or 1.0
                    )
                    dimensions = _fit_size(size, work, scale)
                    pos = _place(anchor, work, dimensions, follows, round(8 * scale))
                    native.TopMost = topmost
                    native.Opacity = opacity
                    windows.position(native, pos, dimensions, scale)
                    self._buttons = windows.buttons()
                    self._sample_window = (native, windows.handle(native))

                _on_form(native, prepare_form)
            elif callable(getattr(native, "get_screen", None)):

                def prepare_gtk():
                    native.set_keep_above(topmost)
                    native.set_opacity(opacity)
                    pointer = self._gtk_pointer(native)
                    if pointer is None:
                        native.resize(*size)
                        return
                    cursor, self._buttons = pointer
                    anchor = cursor if follows else position or native.get_position()
                    screen = native.get_screen()
                    monitor = screen.get_monitor_at_point(*anchor)
                    area = screen.get_monitor_workarea(monitor)
                    work = (area.x, area.y, area.x + area.width, area.y + area.height)
                    dimensions = _fit_size(size, work, 1)
                    native.resize(*dimensions)
                    native.move(*_place(anchor, work, dimensions, follows, 8))

                _on_gtk(prepare_gtk)
            else:
                window.on_top = topmost
                window.resize(*size)
                if mode != "cursor" and position is not None:
                    window.move(*position)
        except Exception as error:
            logger.debug("prepare floating layout: %s", error)

    def save(self, window):
        """Persist position and the optional remembered size atomically."""
        try:
            if self._platform == "Windows":
                native = getattr(window, "native", None)

                def snapshot():
                    handle = self._windows.handle(native)
                    left, top, right, bottom = self._windows.bounds(handle)
                    scale = getattr(native, "_scale", 1.0) or 1.0
                    return (
                        left,
                        top,
                        round((right - left) / scale),
                        round((bottom - top) / scale),
                    )

                geometry = _on_form(native, snapshot)
                if geometry is None:
                    return
            else:
                geometry = window.x, window.y, window.width, window.height
        except Exception as error:
            logger.debug("read floating layout: %s", error)
            return
        x, y, width, height = geometry
        if width <= 0 or height <= 0:
            return
        patch = dict(zip(_POSITION_KEYS, (x, y)))
        if self._cfg.get("floating_remember_size", True):
            patch.update(zip(_SIZE_KEYS, (width, height)))
        self._cfg.save_patch(patch)
        if self._cfg.get("floating_position", "cursor") == "fixed":
            self._fixed = (x, y)

    def gesture(self, window, action):
        """Start a native move or bottom-right resize while the button is down."""
        if action not in ("move", "resize"):
            return False
        native = getattr(window, "native", None)
        try:
            self.preview(window, None)
            if self._platform == "Windows":

                def begin():
                    if not self._windows.gesture(native, action):
                        return False
                    if self._cfg.get("floating_position", "cursor") == "fixed":
                        handle = self._windows.handle(native)
                        self._fixed = self._windows.bounds(handle)[:2]
                    return True

                return bool(_on_form(native, begin))
            if callable(getattr(native, "begin_move_drag", None)):
                from gi.repository import Gdk

                def begin_gtk():
                    event = self._gtk_pointer(native)
                    if not event or Gdk.ModifierType.BUTTON1_MASK not in event[1]:
                        return False
                    x, y = event[0]
                    if action == "move":
                        native.begin_move_drag(1, x, y, Gdk.CURRENT_TIME)
                    else:
                        native.begin_resize_drag(
                            Gdk.WindowEdge.SOUTH_EAST, 1, x, y, Gdk.CURRENT_TIME
                        )
                    return True

                return bool(_on_gtk(begin_gtk))
        except Exception as error:
            logger.debug("start floating window gesture: %s", error)
        return False

    def preview(self, window, path):
        """Show an adjacent nonactivating preview, or close it with None."""
        if self._platform != "Windows":
            return False
        native = (
            self._preview_owner if path is None else getattr(window, "native", None)
        )

        def update():
            if self._preview is not None:
                if (
                    not self._preview.closed
                    and self._preview.path == path
                    and native is self._preview_owner
                ):
                    return True
                self._preview.close()
                self._preview = self._preview_owner = None
            if path is None or not native.Visible or not path.is_absolute():
                return False
            self._preview = _Preview(native, self._windows, path)
            self._preview_owner = native
            return True

        try:
            if path is not None:
                path = Path(path)
            elif self._preview is not None and self._preview.closed:
                self._preview = self._preview_owner = None
                return False
            return bool(_on_form(native, update))
        except Exception as error:
            logger.debug("update floating preview: %s", error)
            return False

    def outside(self, window):
        """Report a newly pressed mouse button outside the panel rectangle."""
        native = getattr(window, "native", None)
        try:
            if self._platform == "Windows":
                sample = self._sample_window
                if sample is None or sample[0] is not native:
                    return False
                windows = self._windows
                buttons = windows.buttons()
                previous, self._buttons = self._buttons, buttons
                if previous is None or not buttons - previous:
                    return False
                return not _inside(windows.cursor(), windows.bounds(sample[1]))
            if callable(getattr(native, "get_screen", None)):

                def check():
                    pointer = self._gtk_pointer(native)
                    if not pointer:
                        return False
                    cursor, buttons = pointer
                    previous, self._buttons = self._buttons, buttons
                    if previous is None or not buttons - previous:
                        return False
                    x, y = native.get_position()
                    width, height = native.get_size()
                    return not _inside(cursor, (x, y, x + width, y + height))

                return bool(_on_gtk(check))
        except Exception as error:
            logger.debug("check outside floating window: %s", error)
        return False

    def stop(self):
        """Release the preview and clear the mouse sample."""
        self.preview(None, None)
        self._buttons = None
        self._sample_window = None
