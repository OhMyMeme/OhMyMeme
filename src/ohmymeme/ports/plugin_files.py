from collections.abc import Callable
from pathlib import Path
from typing import Protocol


class PluginFilesPort(Protocol):
    # 解析工作区或包根中的实际普通文件。
    def local_file(self, root: Path, value: str) -> Path: ...

    # 在工作区产生受限大小的元数据文件和完整性投影。
    def snapshot(self, workspace: Path, data: object) -> dict: ...

    # 读取受限大小的工作区元数据。
    def read_metadata(self, workspace: Path, value: str) -> bytes: ...

    # 将图库导出回调的产物限定于工作区临时文件。
    def export_file(
        self, workspace: Path, name: str, export: Callable[[str, Path], object]
    ) -> dict: ...

    # 在工作区生成预览及其完整性投影。
    def export_preview(
        self, workspace: Path, suffix: str, render: Callable[[Path], dict]
    ) -> dict: ...

    # 解析包内声明资源并按需校验摘要。
    def resource(self, root: Path, value: str, digest: str | None) -> str: ...
