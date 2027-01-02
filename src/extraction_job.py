"""设置页共用的单任务提取队列。"""

import logging
import threading
from uuid import uuid4

from .extraction import run_extraction

logger = logging.getLogger(__name__)


class ExtractionJob:
    # 同一个宿主的设置窗口重开后，仍可查询原任务。
    def __init__(self):
        self._lock = threading.Lock()
        self._state = {"status": "idle"}
        self._stop = threading.Event()

    def snapshot(self, job_id=""):
        with self._lock:
            if job_id and job_id != self._state.get("job_id"):
                return {"status": "error", "errors": ["任务已过期"]}
            return dict(self._state)

    def cancel(self, job_id):
        with self._lock:
            if not job_id or self._state.get("job_id") != job_id:
                return {"ok": False}
            self._stop.set()
            return {"ok": True}

    def start(self, source, extractor, options, batch, finish):
        with self._lock:
            if self._state["status"] == "running":
                return {"ok": False, "error": "已有提取任务在运行"}
            job_id = uuid4().hex
            self._stop = threading.Event()
            self._state = {"status": "running", "job_id": job_id, "source": source}
            worker = threading.Thread(
                target=self._run, args=(extractor, options, batch, finish), daemon=True
            )
            try:
                worker.start()
            except RuntimeError as exc:
                self._state = {"status": "error", "errors": [str(exc)]}
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "job_id": job_id}

    # 真正结束前保持互斥，避免清单尚未刷新就启动下一个任务。
    def _progress(self, snapshot):
        with self._lock:
            self._state.update(snapshot, status="running")
            self._state["errors"] = list(snapshot.get("errors", []))

    def _run(self, extractor, options, batch, finish):
        try:
            try:
                result = run_extraction(
                    extractor,
                    options,
                    import_batch=batch,
                    should_stop=self._stop.is_set,
                    on_progress=self._progress,
                    on_log=logger.info,
                )
            except BaseException as exc:
                logger.exception("提取失败")
                result = {
                    "status": "error",
                    "errors": [str(exc) or type(exc).__name__],
                }
            try:
                finish()
            except BaseException as exc:
                logger.exception("刷新图库失败")
                result["status"] = "error"
                result.setdefault("errors", []).append(
                    f"刷新图库失败：{str(exc) or type(exc).__name__}"
                )
        finally:
            with self._lock:
                self._state.update(result)


current_job = ExtractionJob()
