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
    def register(self, hotkey: str, callback: Callable[[], None]) -> bool: ...

    def change(self, hotkey: str, persist: Callable[[], None]) -> bool: ...

    def unregister(self) -> None: ...


class TrayPort(StopPort, Protocol):
    def start(self) -> None: ...


class WindowPort(StopPort, Protocol):
    def set_on_hotkey_change(
        self, callback: Callable[[str, Callable[[], None]], bool]
    ) -> None: ...

    def start(self) -> bool: ...

    def toggle_hotkey_safe(self) -> None: ...

    def toggle_safe(self) -> None: ...
