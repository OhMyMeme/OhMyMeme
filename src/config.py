"""配置管理 - 本地JSON配置文件，密钥字段加密存储"""

import json
import os
import platform
import threading
import time
from pathlib import Path

from . import __version__
from .crypto_util import decrypt_data, encrypt_data

APP_NAME = "OhMyMeme"

# 目录存在性复查间隔：逐行读目录属性时避免每次 mkdir，同时容忍运行期被外部删除
_DIR_RECHECK_S = 5.0

# 当前配置文件版本（与软件版本同步，用于数据迁移）
_CONFIG_VERSION = __version__

# 已移除设置页开关的固定默认值（无 UI，行为保持默认）
_FIXED_CLOUD_TOGGLES = {
    "sync_auto_fetch_index": False,
    "sync_remove_local": False,
    "sync_hide_upload_warning": False,
    "show_upload_progress": True,
    "show_upload_done": True,
    "show_download_progress": True,
    "show_download_done": True,
}

# 仅通过本机专用入口修改，不参与批量设置和设备互传。
_LOCAL_ONLY_KEYS = {"grid_zoom"}
_BULK_EXCLUDED_KEYS = _FIXED_CLOUD_TOGGLES.keys() | _LOCAL_ONLY_KEYS

# ~~~ 加密字段列表 ~~~（写入前自动加密，读取时自动解密）
_SECRET_KEYS = {
    "s3_access_key",
    "s3_secret_key",
    "r2_access_key_id",
    "r2_secret_access_key",
    "ftp_password",
    "webdav_password",
    "lan_secret",
}

# ~~~ 导入限制 ~~~（超过限制的图片拒绝入库）
_IMPORT_MAX_PX = 2560  # 最长边像素上限（超过 2K）
_IMPORT_MAX_BYTES = 20 * 1024 * 1024  # 文件大小上限（20 MiB）


def import_limits():
    """返回导入限制 (max_bytes, max_px)；0 表示该维度不限制"""
    if get_config().get("import_no_limit", False):
        return 0, 0
    return _IMPORT_MAX_BYTES, _IMPORT_MAX_PX


def exceeds_import_limit(fsize, width=0, height=0):
    """是否超出导入大小/分辨率限制"""
    max_bytes, max_px = import_limits()
    if max_bytes and fsize > max_bytes:
        return True
    if max_px and (width > max_px or height > max_px):
        return True
    return False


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
        # 向导
        "guide": "",  # 设置向导完成标记（"ok"）
        # 全局设置
        "hotkey": "Ctrl+Alt+N",
        "hotkey_show_at_mouse": False,
        "disable_auto_hide": False,  # 关闭自动隐藏（复制/拖拽成功后保持窗口可见）
        "auto_start": False,
        "silent_start": False,
        "language": "zh-CN",
        # 缓存设置
        "cache_max_size_mb": 500,
        "thumbnail_size": 150,
        "grid_zoom": 0,
        "cache_dir": "",  # 自定义表情包存储目录（空=默认 data_dir/cache）
        # 本地备份
        "backup_dir": "",  # 自定义备份输出目录（空=默认 data_dir/backups）
        # 导入限制
        "import_no_limit": False,  # 关闭后不限制导入图片大小/分辨率
        # 云端同步
        "sync_auto_fetch_index": False,
        "sync_auto_sync": False,
        "sync_type": "",  # "ftp" | "s3" | "r2" | ""
        "sync_interval_minutes": 60,
        "sync_delete_remote": False,  # 上传时删除远端文件
        "sync_remove_local": False,  # 下载时删除本地多余文件
        "sync_hide_upload_warning": False,  # 不再提醒上传警告
        "sync_threads": 3,  # 同步并发线程数（1-8）
        "manifest_include_tags": True,  # 将标签写入 meme-index.json 清单
        "manifest_include_collections": True,  # 将分组写入 meme-index.json 清单
        "manifest_include_favorites": True,  # 将收藏夹写入 meme-index.json 清单
        "cloud_direct": True,  # 云端直接使用（缺失表情点击下载；默认开启）
        "cloud_thumb_auto_push": True,  # 启动时静默检测云端缺失缩略图并后台上传
        "show_upload_progress": True,  # 上传时显示进度条
        "show_upload_done": True,  # 上传完毕显示提示
        "show_download_progress": True,  # 下载时显示进度条
        "show_download_done": True,  # 下载完毕显示提示
        # FTP
        "ftp_host": "",
        "ftp_port": 21,
        "ftp_user": "",
        "ftp_password": "",
        "ftp_path": "/",
        # S3
        "s3_endpoint": "",
        "s3_region": "",
        "s3_bucket": "",
        "s3_access_key": "",
        "s3_secret_key": "",
        "s3_path": "",
        "s3_addressing_style": "virtual",
        "s3_signature_version": "s3",
        # R2
        "r2_account_id": "",
        "r2_access_key_id": "",
        "r2_secret_access_key": "",
        "r2_bucket": "",
        "r2_path": "",
        # WebDAV
        "webdav_url": "",
        "webdav_user": "",
        "webdav_password": "",
        "webdav_path": "",
        "webdav_timeout": 30,  # WebDAV 请求超时（秒）
        "webdav_allow_insecure": False,  # 忽略 WebDAV 自签名/不受信任证书
        # 复制设置
        # 0不处理；1webp缩放；2转gif；3转gif隐写原图；4仅改后缀为gif
        "copy_resize_mode": 4,
        "copy_resize_max": 200,  # 缩放后最长边像素
        "copy_avoid_webp": False,  # 复制时避免 WebP（动图转 GIF，静态转 JPG）
        # 局域网互联
        "lan_port": 17852,  # 局域网服务端口
        "lan_secret": "",  # 互联访问密钥（加密存储）
        # Telegram 导入
        "tg_tdata_path": "",  # 手动指定的 Telegram tdata 目录
        # UI
        "theme": "dark",
        "window_x": None,  # None=未保存，交给系统居中（负坐标合法，不能用 -1 当哨兵）
        "window_y": None,
        "window_pos_set": False,  # 是否已由 _save_window_position 真正写过坐标
        "window_width": 0,  # 主窗口宽度持久化（0=默认 960）
        "window_height": 0,  # 主窗口高度持久化（0=默认 640）
        "window_resize_enabled": False,  # 允许拖窗口边框调整大小（主/设置窗口）
        "sort_mode": "manifest",  # 主窗口排序（manifest/name，可带 _desc）
        "settings_window_width": 0,  # 设置窗口宽度持久化（0=默认 720）
        "settings_window_height": 0,  # 设置窗口高度持久化（0=默认 560）
        "auto_play_gif": True,
        "hover_to_play": False,
        "hover_zoom": True,  # 悬停卡片放大预览整图
        "try_original_image": False,
        "show_uncategorized": True,  # 显示「未分类」分组
        "record_recent_use": True,  # 复制时记录最近使用
        "show_startup_animation": True,  # 启动时播放启动动画（关闭时降级 300ms 延时）
        # 插件
        "plugin_dirs": [],  # 额外插件扫描目录（开发直连或集合）
    }

    def __init__(self, path: Path = None):
        self._path = path or (_get_config_dir() / "config.json")
        self._data = dict(self.DEFAULTS)
        self._dirty = False
        self._lock = threading.Lock()
        self._reset_gen = 0
        self._dirs_ready = {}  # 已确保存在的目录，避免每次读属性都 mkdir
        self._cache_dir_memo = (None, None)  # (配置原值, 解析后的路径)
        self._load()

    # --- 公开属性访问 ---

    def get(self, key: str, default=None):
        val = self._data.get(key, default)
        if val is not None and key in _SECRET_KEYS:
            dec = decrypt_data(val)
            return dec if dec else val
        return val

    # 单项更新和直接保存共用相同的密钥处理。
    def _stored_value(self, key, value):
        if key in _SECRET_KEYS and value:
            return encrypt_data(str(value))
        return value

    # 更新内存配置，留待 save 批量写入。
    def set(self, key: str, value):
        value = self._stored_value(key, value)
        with self._lock:
            self._data[key] = value
            self._dirty = True

    @staticmethod
    def valid_grid_zoom(level):
        """校验网格缩放档位"""
        return type(level) is int and -3 <= level <= 4

    def grid_zoom_snapshot(self):
        """在同一锁内读取缩放档位和重置代次"""
        with self._lock:
            level = self._data.get("grid_zoom")
            return {
                "grid_zoom": level if self.valid_grid_zoom(level) else 0,
                "reset_gen": self._reset_gen,
            }

    def set_and_save(self, key, value, expected_gen):
        """单项更新写盘成功后才生效"""
        value = self._stored_value(key, value)
        with self._lock:
            if type(expected_gen) is not int or expected_gen != self._reset_gen:
                return False
            self._save_locked({**self._data, key: value})
            return True

    def __getattr__(self, key):
        if key.startswith("_"):
            raise AttributeError(key)
        val = self._data.get(key)
        if val is not None and key in _SECRET_KEYS:
            val = decrypt_data(val)
        return val

    def __setattr__(self, key, value):
        if key.startswith("_"):
            super().__setattr__(key, value)
        else:
            self.set(key, value)

    def to_dict(self) -> dict:
        """导出纯文本字典（密钥已解密），用于界面展示"""
        result = {}
        for k, v in self._data.items():
            if v is not None and k in _SECRET_KEYS:
                result[k] = decrypt_data(v) or ""
            else:
                result[k] = v
        return result

    def update_from_dict(self, d: dict):
        """从字典批量更新"""
        for k, v in d.items():
            if k in self.DEFAULTS and k not in _BULK_EXCLUDED_KEYS:
                self.set(k, v)

    def reset(self, *, keep=(), persist=False):
        """恢复默认值，保留向导完成标记和指定配置"""
        with self._lock:
            data = dict(self.DEFAULTS)
            for key in ("guide", *keep):
                if key in self._data:
                    data[key] = self._data[key]
            if persist:
                self._save_locked(data)
            else:
                self._data = data
                self._dirty = True
            self._reset_gen += 1

    # --- 持久化 ---

    def _load(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            try:
                with open(self._path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                for k in self.DEFAULTS:
                    if k in raw:
                        self._data[k] = raw[k]
                # 老配置没有 window_pos_set：旧默认值 -1 是「未保存」哨兵，负坐标
                # 放开后它会通过范围校验，清成 None 让窗口回到系统居中；
                # 新版写过坐标时标志为真，-1 是副屏上的合法坐标，原样保留
                if not self._data.get("window_pos_set"):
                    if self._data.get("window_x") == -1:
                        self._data["window_x"] = None
                    if self._data.get("window_y") == -1:
                        self._data["window_y"] = None
                self._migrate(raw)
                if not self.valid_grid_zoom(self._data["grid_zoom"]):
                    self._data["grid_zoom"] = self.DEFAULTS["grid_zoom"]
                    self._dirty = True
            except (json.JSONDecodeError, OSError):
                pass
        self._data.update(_FIXED_CLOUD_TOGGLES)

    def _migrate(self, raw):
        """配置文件版本迁移"""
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
        self._data["version"] = _CONFIG_VERSION
        self._dirty = True

    def save(self):
        """持久化当前配置"""
        with self._lock:
            self._save_locked(self._data)

    # 调用方持有写锁，原子替换成功后再提交内存快照。
    def _save_locked(self, data):
        import tempfile

        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            prefix=".config-",
            suffix=".tmp",
            dir=str(self._path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        self._data = data
        self._dirty = False

    @property
    def config_dir(self) -> Path:
        return self._path.parent

    def _ensure_dir(self, d):
        """确保目录存在（同一路径最多每 _DIR_RECHECK_S 复查一次，兼顾自愈与开销）"""
        last = self._dirs_ready.get(d)
        now = time.monotonic()
        if last is not None and now - last < _DIR_RECHECK_S:
            return d
        d.mkdir(parents=True, exist_ok=True)
        self._dirs_ready[d] = now
        return d

    @property
    def data_dir(self) -> Path:
        return self._ensure_dir(_get_data_dir())

    @property
    def cache_dir(self) -> Path:
        custom = self.get("cache_dir")
        if custom:
            # 自定义目录每次 resolve() 都要几次系统调用（约 0.6ms），
            # 逐行读属性时同样要上千次；配置值不变就复用解析结果
            raw, resolved = self._cache_dir_memo
            if raw != custom:
                resolved = Path(custom).expanduser().resolve()
                self._cache_dir_memo = (custom, resolved)
            d = resolved
        else:
            d = self.data_dir / "cache"
        return self._ensure_dir(d)

    @property
    def thumbnail_dir(self) -> Path:
        return self._ensure_dir(self.data_dir / "thumbnails")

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


def guide_ok() -> bool:
    """设置向导是否已完成（config.json 的 guide 标记）"""
    cfg = get_config()
    v = cfg.get("guide")
    if v == "ok":
        return True
    # 旧版写在 meme-index.json 清单里：读到即迁移到配置文件
    from .manifest import load as load_manifest

    legacy = load_manifest().get("guide")
    if legacy:
        cfg.set("guide", legacy)
        cfg.save()
        v = legacy
    return v == "ok"


def set_guide_ok():
    """标记设置向导已完成（写入 config.json）"""
    cfg = get_config()
    cfg.set("guide", "ok")
    cfg.save()
