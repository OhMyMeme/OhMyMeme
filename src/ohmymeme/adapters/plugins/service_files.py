import hashlib
import json
import os
import tempfile
from pathlib import Path

MAX_SHARED_METADATA_BYTES = 64 * 1024 * 1024


class PluginFiles:
    # 路径只允许根内存在的普通文件，拒绝逃逸与不安全段。
    def local_file(self, root, value):
        if (
            not isinstance(value, str)
            or not value
            or "\\" in value
            or ":" in value
            or any(part in ("", ".", "..") for part in value.split("/"))
            or any(ord(character) < 32 for character in value)
        ):
            raise ValueError("unsafe_service_path")
        try:
            root = Path(root).resolve(strict=True)
            path = (root / value).resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("unsafe_service_path")
        except (OSError, RuntimeError):
            raise ValueError("unsafe_service_path") from None
        return path

    # 仅发布当前工作区的相对路径、长度和文件摘要。
    def _projection(self, workspace, target):
        with target.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        return {
            "path": target.relative_to(workspace).as_posix(),
            "size": target.stat().st_size,
            "sha256": digest,
        }

    # 快照生成失败时只回收本次创建的临时文件。
    def snapshot(self, workspace, data):
        workspace = Path(workspace)
        fd, output = tempfile.mkstemp(prefix="snapshot-", suffix=".json", dir=workspace)
        target = Path(output)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(
                    data,
                    handle,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                )
            if target.stat().st_size > MAX_SHARED_METADATA_BYTES:
                raise ValueError("metadata_too_large")
            return self._projection(workspace, target)
        except BaseException:
            target.unlink(missing_ok=True)
            raise

    # 大小准入在读取前执行，之后仍由调用方复核任务状态。
    def read_metadata(self, workspace, value):
        path = self.local_file(workspace, value)
        if path.stat().st_size > MAX_SHARED_METADATA_BYTES:
            raise ValueError("metadata_too_large")
        return path.read_bytes()

    # 导出目标先登记为当前工作区文件，回调失败不残留半成品。
    def export_file(self, workspace, name, export):
        workspace = Path(workspace)
        fd, output = tempfile.mkstemp(prefix="export-", dir=workspace)
        os.close(fd)
        target = Path(output)
        try:
            export(name, target)
            return self._projection(workspace, target)
        except BaseException:
            target.unlink(missing_ok=True)
            raise

    # 预览只发布至当前工作区，编码或摘要失败均回收目标。
    def export_preview(self, workspace, suffix, render):
        workspace = Path(workspace).resolve()
        fd, output = tempfile.mkstemp(prefix="preview-", suffix=suffix, dir=workspace)
        os.close(fd)
        target = Path(output)
        try:
            metadata = render(target)
            return {**metadata, **self._projection(workspace, target)}
        except BaseException:
            target.unlink(missing_ok=True)
            raise

    # 摘要只校验当前声明的包内资源，不添加网络获取或签名机制。
    def resource(self, root, value, digest):
        path = self.local_file(root, value)
        if digest is not None:
            with path.open("rb") as handle:
                actual = hashlib.file_digest(handle, "sha256").hexdigest()
            if actual != digest:
                raise ValueError("resource_digest_mismatch")
        return str(path)
