"""设置应用用例。"""

import logging

from ohmymeme.core.plugins.dependency_index import normalize_indexes
from ohmymeme.core.plugins.dependency_materializer import DependencyError

logger = logging.getLogger(__name__)


class Settings:
    """协调配置与平台设置副作用，不依赖桌面 UI。"""

    def __init__(self, config, is_auto_start_enabled, set_auto_start):
        self._config = config
        self._is_auto_start_enabled = is_auto_start_enabled
        self._set_auto_start = set_auto_start

    def get_settings(self):
        data = self._config.to_dict()
        return data | {"auto_start": self._is_auto_start_enabled()}

    def save_settings(self, settings):
        if not isinstance(settings, dict):
            return None
        if "dependency_indexes" in settings:
            try:
                normalize_indexes(settings["dependency_indexes"])
            except DependencyError as error:
                raise ValueError("dependency_indexes_invalid") from error
        previous = self._config.to_dict()
        self._config.update_from_dict(settings)
        self._config.save()
        if "auto_start" in settings:
            try:
                self._set_auto_start(settings["auto_start"])
            except Exception as error:
                # 自启副作用失败时回滚已持久化配置，并把失败交给上层提示用户
                logger.warning("设置开机自启失败，已回滚配置: %s", error)
                self._config.update_from_dict(previous)
                self._config.save()
                raise ValueError("auto_start_failed") from error
        return settings.get("hotkey")

    def reset_settings(self):
        cache_dir = self._config.get("cache_dir", "")
        self._config.reset()
        if cache_dir:
            self._config.set("cache_dir", cache_dir)
        self._config.save()
        self._set_auto_start(False)
        return self.get_settings()
