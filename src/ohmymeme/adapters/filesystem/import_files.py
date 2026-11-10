import os

from ohmymeme.adapters.filesystem.atomic_repository import AtomicFileRepository
from ohmymeme.adapters.filesystem.journal import atomic_json_write
from ohmymeme.domain.paths import is_safe_dir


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
