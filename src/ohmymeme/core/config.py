"""宿主公共配置；扩展私有设置由独立存储管理。"""

import json
import logging
import os
import platform
import threading
from contextlib import contextmanager
from pathlib import Path

from .. import __version__

APP_NAME = "OhMyMeme"
logger = logging.getLogger(__name__)

# 当前配置文件版本（与软件版本同步，用于数据迁移）
_CONFIG_VERSION = __version__

# ~~~ 导入限制 ~~~（超过限制的图片拒绝入库）
_IMPORT_MAX_PX = 2560  # 最长边像素上限（超过 2K）
_IMPORT_MAX_BYTES = 20 * 1024 * 1024  # 文件大小上限（20 MiB）

_REMOVED_KEYS = {"auto_paste_meme", "window_width", "window_height"}
_CONFIG_LOCKS = {}
_CONFIG_LOCKS_GUARD = threading.Lock()


class ConfigCorrupt(RuntimeError):
    """配置文件不是可安全读取的 JSON 对象。"""


@contextmanager
def _config_lock(path):
    resolved = path.resolve()
    with _CONFIG_LOCKS_GUARD:
        lock = _CONFIG_LOCKS.setdefault(resolved, threading.Lock())
    with lock:
        lock_path = path.with_name(path.name + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+b") as handle:
            handle.seek(0)
            handle.write(b"0")
            handle.flush()
            locked = False
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                locked = True
                yield
            finally:
                if locked:
                    if os.name == "nt":
                        import msvcrt

                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _get_config_dir() -> Path:
    """跨平台配置目录"""
    if platform.system() == "Windows":
        base = os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")
    elif platform.system() == "Darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
    return Path(base) / APP_NAME


def _get_data_dir() -> Path:
    """跨平台数据/缓存目录"""
    if platform.system() == "Windows":
        base = os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")
    elif platform.system() == "Darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")
    return Path(base) / APP_NAME


class Config:
    """应用配置"""

    DEFAULTS = {
        # 版本（用于数据迁移）
        "version": "",
        # 全局设置
        "hotkey": "Ctrl+Alt+N",
        "hotkey_show_at_mouse": False,
        "auto_start": False,
        "silent_start": False,
        "language": "zh-CN",
        # 缓存设置
        "cache_max_size_mb": 500,
        "thumbnail_size": 150,
        "cache_dir": "",  # 自定义表情包存储目录（空=默认 data_dir/cache）
        "backup_dir": "",  # 自定义备份目录（空=默认 data_dir/backups）
        # 云端同步
        "sync_auto_fetch_index": False,
        "sync_auto_sync": False,
        "sync_connection": None,
        "sync_interval_minutes": 60,
        "sync_delete_remote": False,  # 上传时删除远端文件
        "sync_remove_local": False,  # 下载时删除本地多余文件
        "sync_hide_upload_warning": False,  # 不再提醒上传警告
        "sync_threads": 3,  # 同步并发线程数（1-8）
        "show_upload_progress": True,  # 上传时显示进度条
        "show_upload_done": True,  # 上传完毕显示提示
        "show_download_progress": True,  # 下载时显示进度条
        "show_download_done": True,  # 下载完毕显示提示
        # 复制设置
        "copy_resize_mode": 1,  # 0不处理；1webp缩放；2转gif；3转gif隐写原图
        "copy_resize_max": 200,  # 缩放后最长边像素
        # UI
        "theme": "dark",
        "window_x": -1,
        "window_y": -1,
        "auto_play_gif": True,
        "hover_to_play": False,
        "try_original_image": False,
        "show_uncategorized": True,  # 显示「未分类」分组
        "record_recent_use": True,  # 复制时记录最近使用
        "show_startup_animation": True,  # 启动时播放启动动画（关闭时降级 300ms 延时）
        "disabled_plugins": [],  # 已禁用的插件 ID 列表（重启后生效）
        "dependency_indexes": None,  # 插件依赖镜像列表（None=使用默认镜像）
        "dependency_probe": True,  # 安装依赖前是否并发探测镜像
    }

    def __init__(self, path: Path = None, data_dir: Path = None):
        self._path = path or (_get_config_dir() / "config.json")
        self._data_dir = data_dir
        self._data = dict(self.DEFAULTS)
        self._dirty = False
        self._changes = set()
        self._cache_dir = None
        self._cache_dir_source = None
        self._load()

    # --- 公开属性访问 ---

    def get(self, key: str, default=None):
        return self._data.get(key, default)

    def set(self, key: str, value):
        self._data[key] = value
        self._changes.add(key)
        self._dirty = True

    def __getattr__(self, key):
        if key.startswith("_"):
            raise AttributeError(key)
        return self._data.get(key)

    def __setattr__(self, key, value):
        if key.startswith("_"):
            super().__setattr__(key, value)
        else:
            self.set(key, value)

    def to_dict(self) -> dict:
        """仅展示宿主拥有的公共设置。"""
        return {key: self._data[key] for key in self.DEFAULTS}

    def update_from_dict(self, d: dict):
        """从字典批量更新"""
        for k, v in d.items():
            if k in self.DEFAULTS:
                self.set(k, v)

    def reset(self):
        """恢复出厂默认值"""
        self._data = dict(self.DEFAULTS)
        self._changes.update(self.DEFAULTS)
        self._dirty = True

    # --- 持久化 ---

    def _load(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            raw = self._read_raw()
            for k in self.DEFAULTS:
                if k in raw:
                    self._data[k] = raw[k]
            self._migrate(raw)

    def _migrate(self, raw):
        """配置文件版本迁移"""
        saved_ver = raw.get("version", "")
        if saved_ver == _CONFIG_VERSION:
            return
        # 0.2.0 及之前：删除 window_width/window_height
        for k in ("window_width", "window_height"):
            self._data.pop(k, None)
        # 旧布尔开关迁移到 copy_resize_mode（旧配置里没有 copy_resize_mode 键）
        if "copy_resize_mode" not in raw and (
            "copy_resize_enabled" in raw or "experimental_stego" in raw
        ):
            if raw.get("experimental_stego"):
                self._data["copy_resize_mode"] = 3
            elif raw.get("copy_resize_enabled") is False:
                self._data["copy_resize_mode"] = 0
        self._data["version"] = _CONFIG_VERSION
        self._changes.add("version")
        self._dirty = True

    def _read_raw(self):
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ConfigCorrupt("invalid configuration JSON") from error
        except OSError as error:
            raise ConfigCorrupt("configuration file unavailable") from error
        if not isinstance(raw, dict):
            raise ConfigCorrupt("invalid configuration JSON")
        return raw

    def _snapshot(self, current):
        saved = {k: v for k, v in current.items() if k not in _REMOVED_KEYS}
        for key, value in self.DEFAULTS.items():
            if key not in saved or key in self._changes:
                saved[key] = self._data[key]
        for key in self._changes - self.DEFAULTS.keys():
            saved[key] = self._data[key]
        return saved

    def save(self):
        """持久化到磁盘（加锁，防止 pywebview 多线程并发写坏文件）"""
        with _config_lock(self._path):
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(self._path.name + ".tmp")
            try:
                current = self._read_raw() if self._path.exists() else {}
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self._snapshot(current), f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self._path)
            finally:
                if tmp.exists():
                    tmp.unlink()
            self._dirty = False
            self._changes.clear()

    @property
    def config_dir(self) -> Path:
        return self._path.parent

    @property
    def data_dir(self) -> Path:
        d = self._data_dir or _get_data_dir()
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def cache_dir(self) -> Path:
        custom = self.get("cache_dir")
        if self._cache_dir is None or custom != self._cache_dir_source:
            self._cache_dir = self._resolve_cache_dir(custom)
            self._cache_dir_source = custom
        return self._cache_dir

    def _resolve_cache_dir(self, custom) -> Path:
        # 配置目录不可用时回退默认目录，保证存储盘缺席也能启动
        fallback = self.data_dir / "cache"
        if custom:
            try:
                configured = Path(custom).expanduser().resolve()
                configured.mkdir(parents=True, exist_ok=True)
                return configured
            except (OSError, ValueError) as error:
                logger.warning(
                    "自定义表情包目录不可用，本次使用默认目录 %s: %s",
                    fallback,
                    error,
                )
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

    @property
    def thumbnail_dir(self) -> Path:
        d = self.data_dir / "thumbnails"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def db_path(self) -> Path:
        return self.data_dir / "memes.db"


# 全局单例
_config = None


def get_config() -> Config:
    global _config
    if _config is None:
        _config = Config()
    return _config
