from pathlib import Path
from threading import Lock

INDEX_FILENAME = "meme-index.json"
RECOVERY_MARKER_FILENAME = ".import-recovery.json"

_MAX_DIR_SEGMENT = 64
_MAX_DIR_LENGTH = 255


def is_safe_filename(name):
    return (
        isinstance(name, str)
        and bool(name)
        and name not in (".", "..")
        and not name.startswith((".", "/", "\\", "~", ".."))
        and "/" not in name
        and "\\" not in name
    )


def is_safe_dir(value):
    # 校验相对缓存根的 POSIX 目录串：空串为根，逐段拒绝越界与非法内容
    if not isinstance(value, str):
        return False
    if value == "":
        return True
    if len(value) > _MAX_DIR_LENGTH or value.startswith("/") or value.endswith("/"):
        return False
    if "\\" in value:
        return False
    for segment in value.split("/"):
        if not segment or len(segment) > _MAX_DIR_SEGMENT:
            return False
        if segment in (".", "..") or segment.startswith("."):
            return False
        if ":" in segment:
            return False
        if any(ord(character) < 32 or ord(character) == 127 for character in segment):
            return False
    return True


def resolve_in(cache_dir, filename, rel_path=""):
    # 唯一解析入口：basename 与相对目录均须通过安全检查，非法返回 None
    if not is_safe_filename(filename) or not is_safe_dir(rel_path):
        return None
    root = Path(cache_dir)
    return root / rel_path / filename if rel_path else root / filename


def locate_in(cache_dir, filename, rel_path=""):
    # 先按 rel_path 直连，失败再递归查找，保持渲染侧历史兜底
    if not is_safe_filename(filename):
        return None
    direct = resolve_in(cache_dir, filename, rel_path)
    if direct is not None and direct.is_file():
        return direct
    root = Path(cache_dir)
    fallback = root / filename
    if rel_path and fallback.is_file():
        return fallback
    for candidate in root.rglob(filename):
        if candidate.is_file():
            return candidate
    return None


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
        return self._static_root / "worker-runtime"

    @property
    def adb_help_path(self):
        return self._static_root / "adb-help.txt"

    @property
    def offsets_path(self):
        return self._config_root / "offsets.json"

    @property
    def plugin_manifest_path(self):
        return self._config_root / "plugin-manifest.json"

    @property
    def _static_root(self):
        if self.frozen_layout:
            return self.package_root
        return self.package_root.parent

    @property
    def _config_root(self):
        if self.frozen_layout:
            return self.package_root / "config"
        return self.package_root.parent.parent / "config"

    @classmethod
    def for_runtime(cls, user_data_dir):
        # PyInstaller 与 Nuitka 的运行资源使用冻结布局，源码保留原布局。
        import sys

        bundle = getattr(sys, "_MEIPASS", None)
        if bundle is not None:
            return cls.for_frozen(bundle, user_data_dir)
        if "__compiled__" in globals():
            return cls.for_frozen(Path(__file__).resolve().parents[2], user_data_dir)
        if getattr(sys, "frozen", False):
            return cls.for_frozen(Path(sys.executable).parent, user_data_dir)
        return cls.for_source(user_data_dir)

    @classmethod
    def for_source(cls, user_data_dir):
        # 源码布局：Python 包与固定静态资源均位于 src 根下。
        package_root = Path(__file__).parent.parent
        return cls(package_root, user_data_dir, False)

    @classmethod
    def for_frozen(cls, bundle_root, user_data_dir):
        # 冻结布局：打包器把固定资源放入包目录。
        package_root = Path(bundle_root) / "ohmymeme"
        return cls(package_root, user_data_dir, True)
