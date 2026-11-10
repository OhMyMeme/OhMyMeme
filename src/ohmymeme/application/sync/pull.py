"""远端清单的暂存与可恢复提交。"""

import os
import tempfile
import time
from pathlib import Path

from ohmymeme.app.manifest_service import ManifestService, ManifestValidationError
from ohmymeme.app.pull_commit_service import PullCommitError, PullCommitService
from ohmymeme.core.assets import AssetPaths

from . import plan, transfer
from .backends import SyncError

PLAN_TIMEOUT = 300
COMMIT_TIMEOUT = 300


def _remove_local_asset(database, assets, filename):
    # 原图先换入可回滚位置，数据库删除失败时原位恢复。
    row = database.get_by_filename(filename)
    path = assets.locate(filename, (row or {}).get("rel_path") or "")
    backup = None
    try:
        if path is not None and path.exists():
            descriptor, name = tempfile.mkstemp(
                prefix=".pull-remove-", suffix=".bak", dir=path.parent
            )
            os.close(descriptor)
            backup = Path(name)
            try:
                os.replace(path, backup)
            except BaseException:
                backup.unlink(missing_ok=True)
                backup = None
                raise
        if row:
            database.delete_meme(row["id"])
    except BaseException:
        if backup is not None:
            os.replace(backup, path)
        raise
    if backup is not None:
        backup.unlink()
    return backup is not None


def apply_pulled_metadata(projection, database):
    # 元数据只通过数据库的单事务入口发布。
    database.apply_remote_pull_metadata(projection.to_data())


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
    assets = AssetPaths(cfg.data_dir, cfg.cache_dir)
    local_data = ctx.load_manifest()
    remote_data = transfer.download_index(ctx, planning)
    if remote_data is None:
        raise SyncError("no remote manifest available")
    planning.check()
    try:
        projection = ManifestService().parse_data(
            plan._with_remote_dirs(remote_data), strict_hash=True
        )
    except ManifestValidationError as error:
        raise SyncError("远端 manifest 解析失败: %s" % error) from error
    total = len(projection.memes)
    size = sum(meme.file_size for meme in projection.memes)
    ctx.status.reset("download", total, size)
    ctx.status.update(status="downloading", start_time=time.time())
    token = ctx.token.phase(transfer.TRANSFER_TIMEOUT)
    token.check()
    backend = ctx.backend_factory()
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

        result = PullCommitService(
            assets,
            lambda manifest: apply_pulled_metadata(manifest, database),
            lambda manifest: ctx.write_manifest(manifest.to_data()),
            ctx.build_manifest,
            lambda record: PullCommitService.metadata_matches(database, record),
            previous_location=lambda filename: (
                database.get_by_filename(filename) or {}
            ).get("rel_path"),
        ).commit(projection, download, cancelled=before_commit)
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
        backend.close()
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
    if remove_local:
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
                    _remove_local_asset(database, assets, filename)
                )
                (assets.thumbnail_dir / filename).unlink(missing_ok=True)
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
        files_done=total - len(skipped),
        bytes_done=size,
        results=results,
        failed_items=skipped,
    )
    return results
