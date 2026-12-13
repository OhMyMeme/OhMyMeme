"""由外层适配器提供的生命周期能力。"""

from collections.abc import Callable
from typing import Protocol


class StopPort(Protocol):
    def stop(self) -> None: ...


class ClosePort(Protocol):
    def close(self) -> None: ...


class SavePort(Protocol):
    def save(self) -> None: ...


class HotkeyPort(Protocol):
    # 回调只提交窗口请求，绑定切换与投递在同一锁内完成。
    def register(self, hotkey: str, callback: Callable[[], None]) -> bool: ...

    def change(
        self,
        hotkey: str,
        persist: Callable[[], None],
        *,
        on_commit: Callable[[], None] | None = None,
    ) -> bool: ...

    def unregister(self) -> None: ...


class TrayPort(StopPort, Protocol):
    def start(self) -> None: ...


class WindowPort(StopPort, Protocol):
    def set_on_hotkey_change(
        self, callback: Callable[[str, Callable[[], None]], bool]
    ) -> None: ...

    def start(self) -> bool: ...

    def request_hotkey_toggle(self) -> None: ...

    def request_tray_toggle(self) -> None: ...

    def discard_pending_hotkey_toggle(self) -> None: ...
