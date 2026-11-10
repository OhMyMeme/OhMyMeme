from pathlib import Path
from typing import Protocol


class PluginWorkspace(Protocol):
    path: Path

    def cleanup(self) -> None: ...


class PluginWorkspaceFactory(Protocol):
    def create(self, kind: str) -> PluginWorkspace: ...
