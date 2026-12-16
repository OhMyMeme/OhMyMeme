import hashlib
import logging
import os

from ohmymeme.adapters.filesystem.atomic_repository import AtomicFileRepository
from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.adapters.filesystem.media_locator import media_file_version
from ohmymeme.domain.paths import is_safe_dir, is_safe_filename

logger = logging.getLogger(__name__)


def _move_preserving_original(source, target):
    # 只做同盘改名。POSIX 先独占预留目标名，Windows 原生拒绝覆盖。
    if os.name == "nt":
        source.rename(target)
        return
    with target.open("xb") as reserved:
        try:
            source.rename(target)
        except OSError:
            if os.path.samestat(os.fstat(reserved.fileno()), target.lstat()):
                target.unlink()
            raise


class ImportFiles:
    def __init__(self, assets):
        self._assets = assets
        self._repository = AtomicFileRepository(assets)

    @property
    def cache_dir(self):
        return self._assets.cache_dir

    @property
    def data_dir(self):
        return self._assets.data_dir

    @property
    def cache_root(self):
        return str(self.cache_dir.resolve())

    @property
    def data_root(self):
        return str(self.data_dir.resolve())

    def read_path(self, path):
        # 不可读文件与旧导入入口一样视为拒绝。
        try:
            return path.read_bytes()
        except OSError:
            return None

    def quarantine(self, path, data, reason, original=None):
        # 单文件占用、只读或磁盘故障时保留源文件，让其余文件继续重建。
        try:
            return self._quarantine(path, data, reason, original)
        except OSError:
            logger.warning("扫描隔离失败，保留原图 %s", path, exc_info=True)
            return False

    def _quarantine(self, path, data, reason, original):
        # 限定扫描来源和隔离目录，重复项必须还有一份经哈希核实的库内原图。
        root = self.cache_dir.resolve()
        if reason not in ("duplicates", "oversized") or not is_safe_filename(path.name):
            return False
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            return False
        rel = self.relative_dir(path)
        if path.parent.resolve() != root / rel:
            return False
        if reason == "duplicates":
            if not original:
                return False
            kept = self._assets.resolve(
                original["filename"], original.get("rel_path") or ""
            )
            if (
                kept is None
                or not kept.is_file()
                or kept.is_symlink()
                or kept.resolve() == path.resolve()
                or not kept.resolve().is_relative_to(root)
            ):
                return False
            with kept.open("rb") as stream:
                if (
                    hashlib.file_digest(stream, "sha256").hexdigest()
                    != original["file_hash"]
                ):
                    return False
        destination = self.data_dir.resolve()
        name = "scan-quarantine"
        if destination.stat().st_dev != root.stat().st_dev:
            destination = root.parent
            name = f"{root.name}-scan-quarantine"
        for segment in (name, reason, *rel.split("/")):
            if not segment:
                continue
            destination /= segment
            if (
                destination.is_symlink()
                or destination.is_junction()
                or destination.resolve().is_relative_to(root)
            ):
                raise OSError("unsafe_scan_quarantine")
            destination.mkdir(exist_ok=True)
        if path.is_symlink() or path.read_bytes() != data:
            return False
        target = destination / path.name
        index = 0
        while True:
            try:
                _move_preserving_original(path, target)
                break
            except FileExistsError:
                index += 1
                target = destination / f"{path.stem}-{index}{path.suffix}"
        logger.info("扫描移出图片 %s -> %s", path, target)
        return True

    def relative_dir(self, path):
        # 缓存根外或非法目录回退到根目录。
        try:
            relative = path.resolve().parent.relative_to(self.cache_dir.resolve())
        except (OSError, ValueError):
            return ""
        text = relative.as_posix()
        return text if text != "." and is_safe_dir(text) else ""

    def remove_source(self, path, filename, rel_path):
        # 仅移除同一目录中已成功内容寻址的原始文件。
        destination = self._assets.resolve(filename, rel_path)
        if (
            destination is not None
            and path != destination
            and path.parent.resolve() == destination.parent.resolve()
        ):
            path.unlink()

    def target_exists(self, filename, rel_path):
        target = self._assets.resolve(filename, rel_path) or self.cache_dir / filename
        return target.exists()

    def commit_bytes(self, data, extension, rel_path):
        return self._repository.commit_bytes(data, extension, rel_path).created

    def file_version(self, filename, rel_path):
        # 索引以已落盘文件的版本为准。
        return media_file_version(self._assets.resolve(filename, rel_path))

    def manifest_snapshot(self):
        path = self._assets.manifest_path
        return path.read_bytes() if path.exists() else None

    def restore_manifest(self, snapshot, *, cleanup):
        path = self._assets.manifest_path
        if snapshot is None:
            path.unlink(missing_ok=True)
            return
        temporary = path.with_suffix(".restore.tmp")
        try:
            temporary.write_bytes(snapshot)
            os.replace(temporary, path)
        finally:
            if cleanup:
                temporary.unlink(missing_ok=True)

    def read_journal(self):
        marker = self._assets.recovery_marker_path
        return marker.read_text(encoding="utf-8") if marker.exists() else None

    def write_journal(self, record):
        atomic_json_write(self._assets.recovery_marker_path, record)

    def clear_journal(self):
        self._assets.recovery_marker_path.unlink(missing_ok=True)

    def remove_entry(self, filename, rel_path):
        # 恢复时拒绝逃出缓存根及符号链接。
        path = self._assets.resolve(filename, rel_path) or self.cache_dir / filename
        if path.is_symlink() or not path.resolve().is_relative_to(
            self.cache_dir.resolve()
        ):
            raise RuntimeError("invalid_import_recovery_marker")
        path.unlink(missing_ok=True)

    def cleanup_temporary(self):
        failures = []
        for temporary in self.cache_dir.glob(".atomic-*.tmp"):
            try:
                temporary.unlink(missing_ok=True)
            except OSError as error:
                failures.append(f"unlink:{temporary.name}:{error}")
        return failures
