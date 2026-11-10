class SystemController:
    """更新、连接与日志的桌面 Bridge。"""

    def __init__(self, updates, connectivity, log, export_logs, rescan):
        # 所有应用和平台能力由组合根注入。
        self._updates = updates
        self._connectivity = connectivity
        self._log = log
        self._export_logs = export_logs
        self._rescan = rescan

    def check_update(self, debug=False, force=False):
        # 查询更新。
        return self._updates.check(debug, force)

    def get_current_version(self):
        # 返回已注入版本。
        return self._updates.version

    def start_download(self, url):
        # 开始下载。
        return self._updates.start(url)

    def get_download_progress(self):
        # 查询进度。
        return self._updates.progress()

    def run_downloaded_installer(self):
        # 启动安装器。
        return self._updates.install_downloaded()

    def download_update(self, url):
        # 同步下载入口。
        return self._updates.download_and_install(url)

    def check_connectivity(self):
        # 探测受控连接能力。
        return self._connectivity()

    def log(self, msg, level="info"):
        # 转交日志端口。
        return self._log(msg, level)

    def export_logs(self):
        # 原生导出由注入能力执行。
        return self._export_logs()

    def rescan_cache(self):
        # 目录扫描由宿主服务协调。
        return self._rescan()
