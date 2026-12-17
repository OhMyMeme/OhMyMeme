"""宿主公共配置的默认值。"""

FLOATING_DEFAULTS = {
    "floating_position": "cursor",
    "floating_action": "paste",
    "floating_default": "recent",
    "floating_hide_outside": True,
    "disable_auto_hide": False,
    "floating_remember_group": False,
    "floating_remember_size": True,
    "floating_topmost": True,
    "floating_size": 72,
    "floating_opacity": 100,
    "floating_bar": True,
    "floating_preview": True,
    "floating_delay": 350,
    "floating_animation": "always",
}
FLOATING_RANGES = {
    "floating_size": (40, 240),
    "floating_opacity": (20, 100),
    "floating_delay": (0, 5000),
}
_FLOATING_CHOICES = {
    "floating_position": ("cursor", "remember", "fixed"),
    "floating_action": ("paste", "copy", "send"),
    "floating_default": ("recent", "favorites", "all"),
    "floating_animation": ("hover", "always", "never"),
}


def is_valid_floating_setting(key, value):
    # 配置读取与设置保存使用同一规则，布尔值不能冒充整数。
    if type(value) is not type(FLOATING_DEFAULTS[key]):
        return False
    if key in _FLOATING_CHOICES:
        return value in _FLOATING_CHOICES[key]
    if key in FLOATING_RANGES:
        minimum, maximum = FLOATING_RANGES[key]
        return minimum <= value <= maximum
    return True


DEFAULTS = {
    "version": "",
    "hotkey": "Ctrl+Alt+N",
    "hotkey_show_at_mouse": False,
    **FLOATING_DEFAULTS,
    "auto_start": False,
    "silent_start": False,
    "language": "zh-CN",
    "cache_max_size_mb": 500,
    "thumbnail_size": 150,
    "cache_dir": "",
    "backup_dir": "",
    "sync_auto_fetch_index": False,
    "sync_auto_sync": False,
    "sync_connection": None,
    "sync_targets": None,
    "sync_inactive_targets": [],
    "sync_interval_minutes": 60,
    "sync_delete_remote": False,
    "sync_remove_local": False,
    "sync_auto_remove_local": False,
    "sync_hide_upload_warning": False,
    "sync_threads": 3,
    "show_upload_progress": True,
    "show_upload_done": True,
    "show_download_progress": True,
    "show_download_done": True,
    "copy_resize_mode": 1,
    "copy_resize_max": 200,
    "theme": "dark",
    "window_x": -1,
    "window_y": -1,
    "auto_play_gif": True,
    "hover_to_play": False,
    "show_uncategorized": True,
    "record_recent_use": True,
    "show_startup_animation": True,
    "disabled_plugins": [],
    "experimental_commands": False,
}
