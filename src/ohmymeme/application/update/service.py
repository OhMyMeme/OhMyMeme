import hashlib
import logging
import os
import tempfile
import threading
import time

from ohmymeme.domain.update import normalize_sha256

logger = logging.getLogger(__name__)
CHECK_TTL = 24 * 60 * 60


class UpdateService:
    # 检查、下载与安装均通过注入的调用对象运行。
    def __init__(self, check_latest, download, run_installer, default_asset_name):
        self.check_latest = check_latest
        self.download = download
        self.run_installer = run_installer
        self.default_asset_name = default_asset_name
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._threads = set()
        self._generation = 0
        self._checking = False
        self._result = None
        self._result_at = None
        self._hashes = {}
        self._state = {"progress": 0, "status": "idle", "error": "", "path": None}
        self._expected = None

    def _spawn(self, callback):
        # 启动前登记，线程退出才移除。
        self._threads = {thread for thread in self._threads if thread.is_alive()}
        thread = threading.Thread(target=callback, daemon=True)
        self._threads.add(thread)
        try:
            thread.start()
        except Exception:
            self._threads.discard(thread)
            raise
        return thread

    def check_latest_cached(self, force=False):
        # 正在刷新始终 pending；缓存仅在同一代结果中更新。
        with self._lock:
            if not self._checking and not self._cancel.is_set():
                if (
                    not force
                    and self._result is not None
                    and time.time() - self._result_at < CHECK_TTL
                ):
                    return dict(self._result)
                self._checking = True
                generation = self._generation

                def task():
                    try:
                        result, hashes = self.check_latest()
                    except Exception as error:
                        logger.warning("background update check failed: %s", error)
                        result, hashes = {
                            "latest": "",
                            "download_url": "",
                            "has_update": False,
                            "notes": "",
                            "error": str(error),
                        }, {}
                    with self._lock:
                        if generation == self._generation and not self._cancel.is_set():
                            self._result = result
                            self._result_at = time.time()
                            url = result.get("download_url")
                            if url:
                                self._hashes.pop(url, None)
                            self._hashes.update(hashes)
                            self._checking = False

                self._spawn(task)
            return {
                "latest": "",
                "download_url": "",
                "has_update": False,
                "notes": "",
                "error": "",
                "pending": True,
            }

    def reset_check_cache(self):
        # 旧线程的结果不能覆盖重置后的代次。
        with self._lock:
            self._generation += 1
            self._checking = False
            self._result = self._result_at = None

    def get_download_progress(self):
        # 返回状态快照而非共享字典。
        with self._lock:
            return dict(self._state)

    def start_download(self, url):
        # 使用该任务自己的摘要，避免并发请求覆盖。
        with self._lock:
            expected = normalize_sha256(self._hashes.get(url, ""))
            if (
                not url
                or not expected
                or self._cancel.is_set()
                or self._state["status"] == "downloading"
            ):
                return False
            self._state.update(status="downloading", progress=0, error="", path=None)
            self._expected = expected

            def progress(block_count, block_size, total):
                with self._lock:
                    self._state["progress"] = (
                        min(100, int(block_count * block_size * 100 / total))
                        if total > 0
                        else 80
                    )

            def task():
                try:
                    filename = (
                        url.rstrip("/").split("/")[-1] or self.default_asset_name()
                    )
                    dest = os.path.join(tempfile.gettempdir(), filename)
                    self.download(url, dest, progress, expected, self._cancel.is_set)
                    if self._cancel.is_set():
                        raise RuntimeError("cancelled")
                    with open(dest, "rb") as source:
                        actual = hashlib.file_digest(source, "sha256").hexdigest()
                    if actual != expected:
                        os.remove(dest)
                        raise RuntimeError("downloaded asset hash mismatch")
                    with self._lock:
                        self._state.update(path=dest, progress=100, status="done")
                except Exception as error:
                    logger.error("download failed: %s", error)
                    with self._lock:
                        self._state.update(error=str(error), status="error")

            self._download_thread = self._spawn(task)
            return True

    def run_downloaded_installer(self):
        # 只有已完成且摘要已验证的文件可交给平台安装器。
        with self._lock:
            if self._state["status"] != "done" or not self._state["path"]:
                return False
            path, expected = self._state["path"], self._expected
            self._state["status"] = "idle"
        return self.run_installer(path, expected)

    def download_and_install(self, url):
        # 同步入口复用同一受控下载任务，安装前等待任务真正结束。
        if not self.start_download(url):
            return {"ok": False, "error": "download failed"}
        with self._lock:
            thread = self._download_thread
        thread.join()
        if self.get_download_progress()["status"] != "done":
            return {"ok": False, "error": "download failed"}
        ok = self.run_downloaded_installer()
        return {"ok": ok, "error": "" if ok else "run installer failed"}

    def shutdown(self, timeout=None):
        # 取消是请求；只有所有登记线程退出才返回已排空。
        deadline = None if timeout is None else time.monotonic() + max(0, timeout)
        with self._lock:
            self._cancel.set()
            self._generation += 1
            threads = list(self._threads)
        for thread in threads:
            if thread is threading.current_thread():
                continue
            thread.join(
                None if deadline is None else max(0, deadline - time.monotonic())
            )
        with self._lock:
            self._threads = {thread for thread in self._threads if thread.is_alive()}
            return not self._threads
