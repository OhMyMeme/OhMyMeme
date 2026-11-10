class UpdateActions:
    """协调非阻塞更新查询、下载和安装。"""

    def __init__(self, updater, version, debug_enabled, quit_app):
        # 更新服务与窗口生命周期由装配方提供。
        self._updater = updater
        self._version = version
        self._debug_enabled = debug_enabled
        self._quit_app = quit_app

    @property
    def version(self):
        # 返回装配时指定的应用版本。
        return self._version

    def check(self, debug=False, force=False):
        # 更新查询使用共享缓存，调试标志不影响启动阻塞行为。
        info = self._updater.check_latest_cached(force=bool(debug) or bool(force))
        info["current"] = self._version
        if debug or self._debug_enabled():
            info["has_update"] = True
        return info

    def start(self, url):
        # 后台启动下载。
        return self._updater.start_download(url)

    def progress(self):
        # 查询下载进度。
        return self._updater.get_download_progress()

    def install_downloaded(self):
        # 安装器启动成功才安排退出。
        ok = self._updater.run_downloaded_installer()
        if ok:
            self._quit_app()
        return ok

    def download_and_install(self, url):
        # 同步入口统一使用更新服务的校验下载与安装。
        return self._updater.download_and_install(url)
