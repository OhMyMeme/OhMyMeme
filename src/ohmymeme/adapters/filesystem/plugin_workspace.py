import tempfile
from pathlib import Path


class FilesystemPluginWorkspace:
    # 保持临时目录对象存活，清理失败时调用方可重试。
    def __init__(self, root: Path, kind: str):
        root.mkdir(parents=True, exist_ok=True)
        self._directory = tempfile.TemporaryDirectory(prefix=kind + "-", dir=root)
        self.path = Path(self._directory.name)

    def cleanup(self) -> None:
        self._directory.cleanup()


class FilesystemPluginWorkspaces:
    def __init__(self, data_dir: Path):
        self._root = Path(data_dir) / "plugin-workspaces"

    def create(self, kind: str) -> FilesystemPluginWorkspace:
        if kind not in ("task", "service"):
            raise ValueError("invalid_workspace_kind")
        return FilesystemPluginWorkspace(self._root, kind)
