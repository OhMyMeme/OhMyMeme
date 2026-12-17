"""设置应用用例。"""

import logging
from threading import RLock

from ohmymeme.domain.config_defaults import (
    DEFAULTS,
    FLOATING_DEFAULTS,
    is_valid_floating_setting,
)

logger = logging.getLogger(__name__)


class Settings:
    """协调配置与平台设置副作用，不依赖桌面 UI。"""

    def __init__(self, config, is_auto_start_enabled, set_auto_start):
        self._config = config
        self._is_auto_start_enabled = is_auto_start_enabled
        self._set_auto_start = set_auto_start
        self._lock = RLock()

    def get_settings(self):
        # 保存与重置期间只对调用方返回已提交设置。
        with self._lock:
            settings = dict(self._config.to_dict())
            settings.pop("sync_inactive_targets", None)
            settings.pop("sync_targets", None)
            return settings | {"auto_start": self._is_auto_start_enabled()}

    def save_settings(self, settings, change_hotkey=None):
        # 验证候选快捷键后提交设置，再由平台替换有效匹配器。
        if not isinstance(settings, dict):
            return None
        with self._lock:
            self._apply(settings, change_hotkey)
        return settings.get("hotkey")

    def reset_settings(self, change_hotkey=None):
        # 重置与普通设置经过同一提交边界，并保留当前存储根。
        with self._lock:
            defaults = {
                key: value for key, value in DEFAULTS.items() if key != "cache_dir"
            }
            self._apply(defaults, change_hotkey)
            return self.get_settings()

    def _apply(self, settings, change_hotkey):
        # 在触发平台副作用之前校验整个悬浮窗补丁。
        for key in settings.keys() & FLOATING_DEFAULTS.keys():
            if not is_valid_floating_setting(key, settings[key]):
                raise ValueError(f"invalid_floating_setting: {key}")

        # 只有快捷键实际变更时才调用监听器。
        def persist():
            self._persist(settings)

        if (
            change_hotkey is not None
            and "hotkey" in settings
            and settings["hotkey"] != self._config.get("hotkey")
        ):
            if not change_hotkey(settings["hotkey"], persist):
                raise ValueError("hotkey_change_failed")
        else:
            persist()

    def _persist(self, settings):
        # 自启先应用，配置原子写入失败时恢复自启状态。
        auto_start = settings.get("auto_start")
        auto_start_before = (
            self._is_auto_start_enabled() if auto_start is not None else None
        )
        auto_start_changed = auto_start is not None and auto_start != auto_start_before
        try:
            if auto_start_changed and self._set_auto_start(auto_start) is False:
                raise OSError("auto_start_failed")
            self._config.save_patch(settings)
        except Exception as error:
            if auto_start_changed:
                try:
                    if self._is_auto_start_enabled() != auto_start_before:
                        if self._set_auto_start(auto_start_before) is False:
                            raise OSError("auto_start_rollback_failed")
                except Exception:
                    logger.exception("恢复开机自启状态失败")
            logger.warning("保存设置失败: %s", error)
            raise ValueError("settings_save_failed") from error
