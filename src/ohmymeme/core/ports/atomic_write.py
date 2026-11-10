from pathlib import Path
from typing import Protocol


class AtomicWritePort(Protocol):
    def __call__(self, path: Path, data: object) -> None:
        """将 JSON 值原子发布到同一文件系统的目标路径。"""
        ...
