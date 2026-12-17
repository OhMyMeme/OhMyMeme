"""远端清单的暂存与可恢复提交。"""

import hashlib
import time
from pathlib import Path

from ohmymeme.domain.collation import identity_key
from ohmymeme.domain.manifest import ManifestService, ManifestValidationError
from ohmymeme.ports.pull_commit import PullCommitError, PullRemovalChanged

from . import plan, transfer
from .backends import SyncError, close_backend

PLAN_TIMEOUT = 300
COMMIT_TIMEOUT = 300


def pull(
    ctx,
    remove_local=None,
    cancelled=None,
    *,
    preview=False,
    approval=None,
    automatic=False,
    remote_index=None,
):
    # 上层负责 lease 和 operation；提交完成后取消只停止额外删除。
    try:
        if not preview:
            ctx.status.reset("download", 0, 0)
        return _pull_with_commit(
            ctx, remove_local, cancelled, preview, approval, automatic, remote_index
        )
    except Exception as error:
        if not preview:
            ctx.status.update(
                status="cancelled" if ctx.token.cancelled else "error", error=str(error)
            )
        raise


def _check_automatic_conflicts(ctx, local, projection, replacements):
    # 替换计划记录已有源和目标的实际拼写；同内容仍可同步元数据和目录。
    local_by_name = {
        identity_key(name): entry["sha256"]
        for name, entry in plan.index_memes(local).items()
    }
    cache_root = Path(ctx.config.cache_dir).resolve()
    for meme in projection.memes:
        local_hash = local_by_name.get(identity_key(meme.filename))
        if local_hash and local_hash != meme.sha256:
            raise SyncError(f"自动下载跳过：同名文件内容不同（{meme.filename}）")
        for existing in replacements.get(meme.filename, ()):
            if existing is None:
                continue
            filename, directory, _stamp = existing
            path = cache_root / directory / filename
            try:
                ctx.token.check()
                if path.is_symlink() or not path.resolve().is_relative_to(cache_root):
                    raise OSError("unsafe path")
                with path.open("rb") as original:
                    digest = hashlib.file_digest(original, "sha256").hexdigest()
            except OSError:
                raise SyncError(
                    f"自动下载跳过：无法复核已有文件（{meme.filename}）"
                ) from None
            if digest != meme.sha256:
                raise SyncError(f"自动下载跳过：会覆盖已有文件（{meme.filename}）")


def _pull_with_commit(
    ctx, remove_local, cancelled, preview, approval, automatic, remote_index
):
    # 下载阶段可取消，提交服务跨越持久提交边界后不再检查 token。
    cfg = ctx.config
    if remove_local is None:
        remove_local = (getattr(ctx, "policy", None) or cfg).get(
            "sync_remove_local", False
        )
    planning = ctx.token.phase(PLAN_TIMEOUT)
    planning.check()
    root = plan._remote_root(cfg)
    database = ctx.database
    commit_service = ctx.pull_commit
    if commit_service is None:
        raise SyncError("pull_commit_port_required")
    scoped = preview or approval is not None or automatic
    if scoped:
        try:
            commit_service.assert_ready()
        except PullCommitError as error:
            raise SyncError(str(error)) from error
    local_data = ctx.load_manifest()
    remote_data = (
        remote_index
        if remote_index is not None
        else transfer.download_index(ctx, planning)
    )
    if remote_data is None:
        raise SyncError(
            "无法获取远端索引" if automatic else "no remote manifest available"
        )
    planning.check()
    try:
        projection = ManifestService().parse_data(remote_data, strict_hash=True)
        projection.validate_disk_memberships()
    except ManifestValidationError as error:
        raise SyncError("远端 manifest 解析失败: %s" % error) from error
    remote_data = projection.to_data()
    to_delete = plan.pull_deletions(local_data, remote_data, remove_local)
    options = {}
    try:
        if scoped:
            replacements = commit_service.replacement_plan(projection)
        if automatic:
            _check_automatic_conflicts(ctx, local_data, projection, replacements)
        removals = commit_service.removal_plan(database, to_delete) if to_delete else {}
    except (OSError, PullCommitError) as error:
        raise SyncError(str(error)) from error
    if preview or approval is not None:
        scope, _ = plan.transfer_scope(
            ctx,
            "pull",
            remove_local,
            local_data,
            remote_data,
            replacements,
            local_removals=removals,
        )
        if preview:
            return scope
        plan.validate_scope(approval, scope["approval"], "下载范围已变化，请重新预览")
    if scoped:

        def before_write():
            # 暂存后、持久化回执登记前复核已有文件的实际字节。
            if automatic:
                _check_automatic_conflicts(ctx, local_data, projection, replacements)
            ctx.begin_write()

        options.update(replacements=replacements, before_write=before_write)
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

        def staged(size):
            # 只有下载并完成图片校验的文件计入暂存进度。
            ctx.status.increment(files_add=1, bytes_add=size)

        result = commit_service.commit(
            projection, download, cancelled=before_commit, staged=staged, **options
        )
    except PullCommitError as error:
        ctx.status.update(status="error", error=str(error))
        code, _, filename = str(error).partition(":")
        if error.committed_files is not None:
            result = {
                "downloaded": error.committed_files,
                "skipped": len(error.skipped),
                "errors": 1 + len(error.skipped),
                "removed_local": 0,
                "failed_files": [
                    *error.skipped,
                    {"filename": "", "status": "error", "error": "本地索引写入失败"},
                ],
                "committed": True,
                "partial": True,
                "cancelled": bool(ctx.token.cancelled),
                "final_manifest_committed": False,
                "cleanup_pending": True,
            }
            ctx.status.update(results=result, failed_items=result["failed_files"])
            return result
        if code == "cancelled":
            results = {
                "downloaded": 0,
                "skipped": 0,
                "errors": 0,
                "removed_local": 0,
                "failed_files": [],
                "cancelled": True,
                "final_manifest_committed": False,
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
                "final_manifest_committed": False,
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
        "errors": len(skipped),
        "removed_local": 0,
        "failed_files": skipped,
        "cleanup_pending": result["cleanup_pending"],
        "committed": True,
        "final_manifest_committed": True,
    }
    if close_error:
        results["errors"] += 1
        skipped.append({"filename": "", "status": "error", "error": "连接关闭失败"})
        results["removal_interrupted"] = bool(remove_local)
    if remove_local and not close_error:
        removal = ctx.token.phase(COMMIT_TIMEOUT)
        for filename in sorted(to_delete):
            if removal.cancelled or removal.expired or (cancelled and cancelled()):
                results["removal_interrupted"] = True
                break
            try:
                results["removed_local"] += int(
                    commit_service.remove_local(
                        database, filename, expected=removals[filename]
                    )
                )
            except PullRemovalChanged as error:
                results["errors"] += 1
                results["removal_interrupted"] = True
                results["cleanup_pending"] |= error.cleanup_pending
                skipped.append(
                    {"filename": filename, "status": "error", "error": str(error)}
                )
                break
            except Exception as error:
                results["errors"] += 1
                removed = isinstance(error, PullCommitError) and error.committed_files
                if removed:
                    results["removed_local"] += removed
                    results["cleanup_pending"] = True
                    results["final_manifest_committed"] = False
                    results["removal_interrupted"] = True
                skipped.append(
                    {
                        "filename": filename,
                        "status": "error",
                        "error": (
                            "文件已移除，索引或恢复记录等待收尾"
                            if removed
                            else "本地清理失败，请检查保留文件"
                        ),
                    }
                )
                if removed:
                    break
    results["cancelled"] = bool(ctx.token.cancelled or (cancelled and cancelled()))
    results["partial"] = bool(
        results["errors"]
        or results["cleanup_pending"]
        or results.get("removal_interrupted")
    )
    ctx.status.update(
        status=(
            "cancelled"
            if results["cancelled"]
            else "error" if results["partial"] else "done"
        ),
        progress=100,
        files_done=results["downloaded"],
        results=results,
        failed_items=skipped,
    )
    return results
