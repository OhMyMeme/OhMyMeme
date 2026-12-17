"""宿主公共配置；扩展私有设置由独立存储管理。"""

import json
import logging
import os
import platform
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from ohmymeme.domain.config_defaults import (
    DEFAULTS,
    FLOATING_DEFAULTS,
    is_valid_floating_setting,
)

from .. import __version__

APP_NAME = "OhMyMeme"
logger = logging.getLogger(__name__)

# 当前配置文件版本（与软件版本同步，用于数据迁移）
_CONFIG_VERSION = __version__

_REMOVED_KEYS = {
    "auto_paste_meme",
    "try_original_image",
    "settings_window_width",
    "settings_window_height",
}
_LOCAL_CONFIG_KEYS = {
    "window_width",
    "window_height",
    "sync_policies",
    "gallery_sort",
    "floating_x",
    "floating_y",
    "floating_width",
    "floating_height",
    "floating_groups",
}
_CONFIG_LOCKS = {}
_CONFIG_LOCKS_GUARD = threading.Lock()
_DIRECTORY_RECHECK_SECONDS = 5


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


def locked_file(path):
    # 为持久存储提供与配置写入一致的跨进程锁。
    return _config_lock(path)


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
        base = os.environ.get("LOCALAPPDATA")
        if base is None:
            base = Path.home() / "AppData" / "Local"
    elif platform.system() == "Darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = os.environ.get("XDG_DATA_HOME")
        if base is None:
            base = Path.home() / ".local" / "share"
    return Path(base) / APP_NAME


class Config:
    """应用配置"""

    DEFAULTS = DEFAULTS

    def __init__(self, path: Path = None, data_dir: Path = None):
        self._path = path or (_get_config_dir() / "config.json")
        self._data_dir = data_dir
        self._state_lock = threading.Lock()
        self._data = dict(self.DEFAULTS)
        self._dirty = False
        # 每次内存写入都有标记，同值重写也会推迟到下一次提交。
        self._changes = {}
        self._cache_dir = None
        self._cache_dir_source = None
        self._ready_directories = {}
        self._load()

    # --- 公开属性访问 ---

    def get(self, key: str, default=None):
        return self._data.get(key, default)

    def set(self, key: str, value):
        with self._state_lock:
            self._data[key] = value
            self._changes[key] = object()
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
        with self._state_lock:
            self._data = dict(self.DEFAULTS)
            self._changes = dict.fromkeys(self.DEFAULTS, object())
            self._dirty = True

    # --- 持久化 ---

    def _load(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            raw = self._read_raw()
            for k in self.DEFAULTS.keys() | _LOCAL_CONFIG_KEYS:
                if k in raw:
                    self._data[k] = raw[k]
            for key, default in FLOATING_DEFAULTS.items():
                if not is_valid_floating_setting(key, self._data[key]):
                    self._data[key] = default
            self._migrate(raw)

    def _migrate(self, raw):
        """配置文件版本迁移"""
        # 旧版保存任何设置都会写入默认 hover，新版显式选择悬停后保留。
        if raw.get("floating_animation") == "hover" and not raw.get(
            "floating_animation_explicit"
        ):
            self.set("floating_animation", FLOATING_DEFAULTS["floating_animation"])
        # 同版本配置也可能在引入悬浮窗之前写入。
        if "floating_position" not in raw:
            legacy_position = raw.get("hotkey_show_at_mouse")
            if legacy_position is False:
                self._data["floating_position"] = "remember"
        saved_ver = raw.get("version", "")
        if saved_ver == _CONFIG_VERSION:
            return
        # 旧布尔开关迁移到 copy_resize_mode（旧配置里没有 copy_resize_mode 键）
        if "copy_resize_mode" not in raw and (
            "copy_resize_enabled" in raw or "experimental_stego" in raw
        ):
            if raw.get("experimental_stego"):
                self._data["copy_resize_mode"] = 3
            elif raw.get("copy_resize_enabled") is False:
                self._data["copy_resize_mode"] = 0
        self.set("version", _CONFIG_VERSION)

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
        for key in self._changes.keys() - self.DEFAULTS.keys():
            saved[key] = self._data[key]
        return saved

    def save(self):
        """持久化到磁盘（加锁，防止 pywebview 多线程并发写坏文件）"""
        self._save({})

    def save_patch(self, values):
        """原子保存宿主配置补丁，成功后发布到内存。"""
        self._save(
            {
                key: value
                for key, value in values.items()
                if key in self.DEFAULTS or key in _LOCAL_CONFIG_KEYS
            }
        )

    def _save(self, patch):
        # 文件锁序列化提交，状态锁只保护快照与发布，不跨文件 I/O。
        with _config_lock(self._path):
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(self._path.name + ".tmp")
            try:
                current = self._read_raw() if self._path.exists() else {}
                with self._state_lock:
                    revisions = {
                        key: self._changes.get(key)
                        for key in self._changes.keys() | patch.keys()
                    }
                    snapshot = self._snapshot(current) | patch
                    if snapshot.get("floating_animation") == "hover":
                        snapshot["floating_animation_explicit"] = True
                    else:
                        snapshot.pop("floating_animation_explicit", None)
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(snapshot, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self._path)
            finally:
                if tmp.exists():
                    tmp.unlink()
            with self._state_lock:
                for key, revision in revisions.items():
                    if self._changes.get(key) is revision:
                        if key in patch:
                            self._data[key] = patch[key]
                        self._changes.pop(key, None)
                self._dirty = bool(self._changes)

    @property
    def config_dir(self) -> Path:
        return self._path.parent

    @property
    def data_dir(self) -> Path:
        return self._ensure_directory(self._data_dir or _get_data_dir())

    def _ensure_directory(self, path):
        # 在短窗口内复用已创建的目录，运行中外部删除后仍能复查。
        now = time.monotonic()
        checked = self._ready_directories.get(path)
        if checked is None or now - checked >= _DIRECTORY_RECHECK_SECONDS:
            path.mkdir(parents=True, exist_ok=True)
            self._ready_directories[path] = now
        return path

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
        return self._ensure_directory(
            (self._data_dir or _get_data_dir()) / "thumbnails"
        )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "memes.db"
