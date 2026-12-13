from pathlib import Path
from threading import Lock

from ohmymeme.adapters.filesystem.media_locator import locate_in, resolve_in
from ohmymeme.domain.manifest import INDEX_FILENAME
from ohmymeme.domain.paths import is_safe_dir, is_safe_filename

RECOVERY_MARKER_FILENAME = ".import-recovery.json"

__all__ = [
    "INDEX_FILENAME",
    "RECOVERY_MARKER_FILENAME",
    "AssetPaths",
    "ResourceLocator",
    "is_safe_dir",
    "is_safe_filename",
    "locate_in",
    "resolve_in",
]


class AssetPaths:
    """Own user-data media and manifest locations without changing their layout."""

    def __init__(self, data_dir, cache_dir=None):
        self.data_dir = Path(data_dir)
        self.storage_switch_lock = Lock()
        self.cache_dir = (
            Path(cache_dir) if cache_dir is not None else self.data_dir / "cache"
        )

    def rebind_cache(self, cache_dir):
        # 调用方排空写操作后原位重绑定，保留所有既有消费者的对象引用。
        self.cache_dir = Path(cache_dir)

    @property
    def thumbnail_dir(self):
        return self.data_dir / "thumbnails"

    @property
    def manifest_path(self):
        return self.data_dir / INDEX_FILENAME

    @property
    def recovery_marker_path(self):
        return self.data_dir / RECOVERY_MARKER_FILENAME

    def resolve(self, filename, rel_path=""):
        """统一解析缓存文件路径，非法名字或目录返回 None"""
        return resolve_in(self.cache_dir, filename, rel_path)

    def locate(self, filename, rel_path=""):
        """先按 rel_path 直连，失败再递归查找既存文件"""
        return locate_in(self.cache_dir, filename, rel_path)


class ResourceLocator:
    def __init__(self, package_root, user_data_dir, frozen_layout):
        self.package_root = Path(package_root)
        self.user_data_dir = Path(user_data_dir)
        self.frozen_layout = frozen_layout

    @property
    def webui_dir(self):
        return self._static_root / "webui"

    @property
    def resources_dir(self):
        return self._static_root / "resources"

    @property
    def worker_runtime_dir(self):
        bundle_root = self.package_root.parent
        if not self.frozen_layout:
            custom = bundle_root / "worker-runtime"
            if custom.exists():
                return custom
            return bundle_root.parent / "cache/worker-runtime"
        if (
            self.frozen_layout
            and bundle_root.name == "Frameworks"
            and bundle_root.parent.name == "Contents"
            and bundle_root.parent.parent.suffix == ".app"
        ):
            return bundle_root.parent / "Resources" / "worker-runtime"
        return self._static_root / "worker-runtime"

    @property
    def _static_root(self):
        if self.frozen_layout:
            return self.package_root
        return self.package_root.parent

    @classmethod
    def for_runtime(cls, user_data_dir):
        # PyInstaller 与 Nuitka 的运行资源使用冻结布局，源码保留原布局。
        import sys

        bundle = getattr(sys, "_MEIPASS", None)
        if bundle is not None:
            return cls.for_frozen(bundle, user_data_dir)
        if "__compiled__" in globals():
            return cls.for_frozen(Path(__file__).resolve().parents[3], user_data_dir)
        if getattr(sys, "frozen", False):
            return cls.for_frozen(Path(sys.executable).parent, user_data_dir)
        return cls.for_source(user_data_dir)

    @classmethod
    def for_source(cls, user_data_dir):
        # 源码布局：Python 包与固定静态资源均位于 src 根下。
        package_root = Path(__file__).resolve().parents[2]
        return cls(package_root, user_data_dir, False)

    @classmethod
    def for_frozen(cls, bundle_root, user_data_dir):
        # 冻结布局：打包器把固定资源放入包目录。
        package_root = Path(bundle_root) / "ohmymeme"
        return cls(package_root, user_data_dir, True)
