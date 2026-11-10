"""远端清单的暂存与可恢复提交。"""

import time
from pathlib import Path

from ohmymeme.domain.manifest import ManifestService, ManifestValidationError
from ohmymeme.ports.pull_commit import PullCommitError

from . import plan, transfer
from .backends import SyncError, close_backend

PLAN_TIMEOUT = 300
COMMIT_TIMEOUT = 300


def pull(ctx, remove_local=None, cancelled=None):
    # 上层负责 lease 和 operation；提交完成后取消只停止额外删除。
    try:
        ctx.status.reset("download", 0, 0)
        return _pull_with_commit(ctx, remove_local, cancelled)
    except Exception as error:
        ctx.status.update(
            status="cancelled" if ctx.token.cancelled else "error", error=str(error)
        )
        raise


def _pull_with_commit(ctx, remove_local, cancelled=None):
    # 下载阶段可取消，提交服务跨越持久提交边界后不再检查 token。
    cfg = ctx.config
    if remove_local is None:
        remove_local = cfg.get("sync_remove_local", False)
    planning = ctx.token.phase(PLAN_TIMEOUT)
    planning.check()
    root = plan._remote_root(cfg)
    database = ctx.database
    commit_service = ctx.pull_commit
    if commit_service is None:
        raise SyncError("pull_commit_port_required")
    local_data = ctx.load_manifest()
    remote_data = transfer.download_index(ctx, planning)
    if remote_data is None:
        raise SyncError("no remote manifest available")
    planning.check()
    try:
        projection = ManifestService().parse_data(remote_data, strict_hash=True)
    except ManifestValidationError as error:
        raise SyncError("远端 manifest 解析失败: %s" % error) from error
    total = len(projection.memes)
    size = sum(meme.file_size for meme in projection.memes)
    ctx.status.reset("download", total, size)
    ctx.status.update(status="downloading", start_time=time.time())
    token = ctx.token.phase(transfer.TRANSFER_TIMEOUT)
    token.check()
    backend = ctx.backend_factory()
    result = None
    close_error = None
    try:
        backend.connect()

        def download(meme, destination):
            # 取消或失败时清理由当前下载创建、尚未进入 journal 的文件。
            ctx.status.update(current_file=meme.filename)
            path = root.rstrip("/") + "/" + plan.REMOTE_MEME_DIR + "/" + meme.filename
            try:
                token.check()
                return backend.download_file(path, destination)
            except SyncError:
                Path(destination).unlink(missing_ok=True)
                code = "cancelled" if token.cancelled else "download_failed"
                raise PullCommitError(code + ":" + meme.filename) from None

        def before_commit():
            # 此回调仅由提交服务在 staging 完成后调用一次。
            commit = ctx.token.phase(COMMIT_TIMEOUT)
            return bool(
                token.cancelled
                or token.expired
                or commit.cancelled
                or commit.expired
                or (cancelled and cancelled())
            )

        result = commit_service.commit(projection, download, cancelled=before_commit)
    except PullCommitError as error:
        ctx.status.update(status="error", error=str(error))
        code, _, filename = str(error).partition(":")
        if code == "cancelled":
            results = {
                "downloaded": 0,
                "skipped": 0,
                "errors": 0,
                "removed_local": 0,
                "failed_files": [],
                "cancelled": True,
            }
            ctx.status.update(status="cancelled", results=results, failed_items=[])
            return results
        if code == "invalid_staged_asset":
            failed = [
                {"filename": filename, "status": "error", "error": "图片校验失败"}
            ]
            ctx.status.update(failed_items=failed)
            return {
                "downloaded": 0,
                "skipped": 0,
                "errors": 1,
                "removed_local": 0,
                "failed_files": failed,
            }
        if code in {"download_failed", "empty_staged_asset"}:
            ctx.status.update(
                failed_items=[
                    {"filename": filename, "status": "error", "error": "下载失败"}
                ]
            )
            raise SyncError("下载失败") from error
        raise SyncError(str(error)) from error
    finally:
        try:
            close_backend(backend)
        except Exception as error:
            if result is None:
                raise
            close_error = str(error)
    skipped = list(result.get("skipped", []))
    results = {
        "downloaded": total - len(skipped),
        "skipped": len(skipped),
        "errors": 0,
        "removed_local": 0,
        "failed_files": skipped,
        "cleanup_pending": result["cleanup_pending"],
        "committed": True,
    }
    if close_error:
        results["errors"] += 1
        skipped.append({"filename": "", "status": "error", "error": "连接关闭失败"})
        results["removal_interrupted"] = bool(remove_local)
    if remove_local and not close_error:
        removal = ctx.token.phase(COMMIT_TIMEOUT)
        remote_names = {meme.filename for meme in projection.memes}
        for entry in local_data.get("memes", []):
            if removal.cancelled or removal.expired or (cancelled and cancelled()):
                results["removal_interrupted"] = True
                break
            filename = entry.get("filename", "")
            if filename in remote_names:
                continue
            try:
                results["removed_local"] += int(
                    commit_service.remove_local(database, filename)
                )
            except Exception:
                results["errors"] += 1
                skipped.append(
                    {
                        "filename": filename,
                        "status": "error",
                        "error": "本地清理失败，请检查保留文件",
                    }
                )
    ctx.status.update(
        status="done",
        progress=100,
        files_done=results["downloaded"],
        bytes_done=size,
        results=results,
        failed_items=skipped,
    )
    return results
