"""本地清单向对象存储推送。"""

import json
import logging
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ohmymeme.domain.collation import identity_key
from ohmymeme.domain.manifest import INDEX_FILENAME, required_manifest_version
from ohmymeme.ports.pull_commit import PullCommitError

from . import plan, transfer
from .backends import ObjectStoreBackend, SyncError, close_backend

logger = logging.getLogger(__name__)
PLAN_TIMEOUT = 300
COMMIT_TIMEOUT = 300
FINAL_INDEX_TIMEOUT = 60
HEARTBEAT_INTERVAL = 5


# 只在确认有远端变更后调用，沿用当前写租约和已打开的会话。
def _finish_index(ctx, backend, manifest_file, remote_index):
    ctx.coordinator.validate_lease(ctx.lease)
    ctx.lease.assert_generation()
    if isinstance(backend, ObjectStoreBackend):
        return backend.upload_final_index(
            manifest_file, remote_index, time.monotonic() + FINAL_INDEX_TIMEOUT
        )
    return backend.upload_file(manifest_file, remote_index)


# 收尾快照只保留已确认上传和未确认删除的远端项。
def _finish_snapshot(
    ctx,
    backend,
    remote_index,
    local,
    remote,
    confirmed,
    deleted,
    remote_collections,
    *,
    remote_version=5,
):
    data = transfer.heartbeat_data(
        local,
        {name: entry for name, entry in remote.items() if name not in deleted},
        confirmed,
        remote_collections=remote_collections,
        remote_version=remote_version,
    )
    with tempfile.TemporaryDirectory(
        prefix=".remote-final-", dir=ctx.config.data_dir
    ) as directory:
        manifest_file = Path(directory) / INDEX_FILENAME
        manifest_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        if not _finish_index(ctx, backend, manifest_file, remote_index):
            raise SyncError("远端索引收尾上传未确认")


def push(ctx, delete_remote=None, *, preview=False, approval=None):
    # 上层持有 mutation lease 并负责操作资源的准入与排空。
    planning = ctx.token.phase(PLAN_TIMEOUT)
    planning.check()
    cfg = ctx.config
    policy = getattr(ctx, "policy", None) or cfg
    if delete_remote is None:
        delete_remote = policy.get("sync_delete_remote", False)
    root = plan._remote_root(cfg)
    remote_index = root.rstrip("/") + "/" + plan.REMOTE_INDEX
    workers = max(1, min(8, int(policy.get("sync_threads", 3))))
    if preview or approval is not None:
        try:
            ctx.pull_commit.assert_ready()
        except PullCommitError as error:
            raise SyncError(str(error)) from error
    local = ctx.load_manifest()
    if not local.get("memes"):
        if preview or approval is not None:
            raise SyncError("本地索引为空，没有可上传的表情")
        ctx.build_manifest()
        local = ctx.load_manifest()
        if not local.get("memes"):
            raise SyncError("local manifest is empty, nothing to push")
    total = len(local["memes"])
    local_version = required_manifest_version(
        local["memes"], local.get("collections", [])
    )
    size = 0
    paths = {}
    if not preview:
        try:
            rows = ctx.database.get_all(0, 999999)
            paths = {row["filename"]: row.get("rel_path") or "" for row in rows}
        except Exception:
            pass
        for entry in local["memes"]:
            planning.check()
            file = ctx.locate_file(
                entry["filename"], paths.get(entry["filename"], entry.get("dir", ""))
            )
            if file is not None and file.exists():
                size += file.stat().st_size
        ctx.status.reset("upload", total, size)
        ctx.status.update(status="uploading", start_time=time.time())
    backend = None
    aggregated = None
    remote = {}
    remote_collections = ()
    remote_version = 5
    deleted = set()
    completed = None
    final_manifest_committed = False
    final_manifest_attempted = False
    heartbeat_manifest_committed = False
    migration_overwrites = set()
    failed = []
    try:
        planning.check()
        backend = ctx.backend_factory()
        backend.connect()
        planning.check()
        migration = {}
        fetch_kwargs = {
            "verify_missing": preview or approval is not None,
            "migration": migration,
        }
        if local_version == 6:
            fetch_kwargs["target_version"] = local_version
        remote_data = plan.fetch_push_index(backend, root, cfg, **fetch_kwargs)
        if migration and not preview and approval is None:
            raise SyncError("请先预览上传并确认升级远端索引。")
        remote = plan.index_memes(remote_data)
        if migration:
            migration_overwrites = {
                entry["filename"]
                for entry in local["memes"]
                if entry["filename"] in remote
                and remote[entry["filename"]]["sha256"] != entry["sha256"]
            }
        remote_collections = (remote_data or {}).get("collections", [])
        remote_version = (remote_data or {}).get("version", 5)
        if preview or approval is not None:
            unindexed = {entry["filename"] for entry in local["memes"]} - remote.keys()
            existing = set()
            if unindexed:
                try:
                    listing = backend.list_files(
                        root.rstrip("/") + "/" + plan.REMOTE_MEME_DIR
                    )
                except Exception as error:
                    raise SyncError(
                        "无法确认远端同名文件，请检查远端目录读取权限后重新预览"
                    ) from error
                keys = {identity_key(name) for name in unindexed}
                existing = {name for name in listing if identity_key(name) in keys}
            scope, to_delete = plan.transfer_scope(
                ctx, "push", delete_remote, local, remote_data, existing
            )
            if migration:
                scope["migration_version"] = migration["version"]
                scope["target_version"] = local_version
                scope["approval"] = plan.scope_digest(
                    ctx.scope_key,
                    scope["approval"],
                    migration["filename"],
                    local_version,
                )
            if preview:
                return scope
            plan.validate_scope(
                approval, scope["approval"], "上传范围已变化，请重新预览"
            )
        else:
            plan.check_push_names(plan.index_memes(local), remote)
            to_delete = (
                remote.keys() - {entry["filename"] for entry in local["memes"]}
                if delete_remote
                else ()
            )
        planning.check()
        if approval is not None:
            ctx.begin_write()
        if migration:
            plan.backup_remote_index(cfg, migration)
            planning.check()
        backend.ensure_remote_dir(root)
        chunks = plan._chunk_list(local["memes"], min(workers, total))
        aggregated = {
            "uploaded": 0,
            "skipped": 0,
            "errors": 0,
            "bytes": 0,
            "failed": [],
            "confirmed": [],
        }
        token = ctx.token.phase(transfer.TRANSFER_TIMEOUT)
        token.check()
        heartbeat_at = time.monotonic()
        with ThreadPoolExecutor(max_workers=len(chunks)) as executor:
            ctx.lease.start_workers(len(chunks))
            futures = {}
            for index, chunk in enumerate(chunks):
                try:
                    future = executor.submit(
                        transfer.push_worker,
                        ctx,
                        token,
                        chunk,
                        root,
                        remote,
                        paths,
                    )
                except Exception:
                    for pending in chunks[index:]:
                        ctx.lease.worker_done()
                        aggregated["errors"] += len(pending)
                        aggregated["failed"].extend(
                            {
                                "filename": entry["filename"],
                                "status": "error",
                                "error": "传输任务启动失败",
                            }
                            for entry in pending
                        )
                        ctx.status.increment(files_add=len(pending))
                    break
                futures[future] = chunk
            for future in as_completed(futures):
                try:
                    result = future.result()
                except Exception as error:
                    count = len(futures[future])
                    aggregated["errors"] += count
                    aggregated["failed"].extend(
                        {
                            "filename": entry["filename"],
                            "status": "error",
                            "error": "传输连接失败",
                        }
                        for entry in futures[future]
                    )
                    logger.warning("push connection failed: %s", error)
                    ctx.status.increment(files_add=count)
                    continue
                for key in ("uploaded", "skipped", "errors", "bytes"):
                    aggregated[key] += result[key]
                for key in ("failed", "confirmed"):
                    aggregated[key].extend(result[key])
                if (
                    not migration
                    and not token.cancelled
                    and not token.expired
                    and time.monotonic() - heartbeat_at >= HEARTBEAT_INTERVAL
                ):
                    ctx.lease.assert_generation()
                    published = transfer.publish_heartbeat(
                        backend,
                        remote_index,
                        local,
                        remote,
                        aggregated["confirmed"],
                        cfg.data_dir,
                        remote_collections=remote_collections,
                        remote_version=remote_version,
                    )
                    heartbeat_manifest_committed |= published is True
                    heartbeat_at = time.monotonic()
            ctx.lease.wait_for_workers(timeout=1)
        token.check()
        if aggregated["errors"]:
            ctx.status.update(failed_items=aggregated["failed"])
            raise SyncError(
                "%d 个文件上传失败，未更新远端 manifest" % aggregated["errors"]
            )
        failed = list(aggregated["failed"])
        result = {
            "uploaded": aggregated["uploaded"],
            "skipped": aggregated["skipped"],
            "errors": aggregated["errors"],
            "deleted": 0,
            "failed_files": failed,
        }
        commit = ctx.token.phase(COMMIT_TIMEOUT)
        uncertain = []
        remote_dir = root.rstrip("/") + "/" + plan.REMOTE_MEME_DIR
        if to_delete:
            for name in sorted(to_delete):
                if commit.cancelled or commit.expired:
                    result["removal_interrupted"] = True
                    break
                path = remote_dir + "/" + name
                try:
                    removed = backend.delete_file(path)
                except Exception:
                    removed = False
                if removed:
                    deleted.add(name)
                    result["deleted"] += 1
                else:
                    uncertain.append(name)
        if uncertain:
            # 一个可信清单复核整批失败项；存在性探测的 False 可能只是权限错误。
            remaining = None
            if not commit.cancelled and not commit.expired:
                try:
                    remaining = {
                        identity_key(name) for name in backend.list_files(remote_dir)
                    }
                except Exception:
                    logger.warning("无法枚举远端目录以确认删除结果")
            for name in uncertain:
                if remaining is not None and identity_key(name) not in remaining:
                    deleted.add(name)
                    result["deleted"] += 1
                else:
                    failed.append(
                        {
                            "filename": name,
                            "status": "unknown" if remaining is None else "error",
                            "error": (
                                "删除结果不确定，将在下次同步复核"
                                if remaining is None
                                else "远端删除失败（文件仍存在）"
                            ),
                        }
                    )
                    result["errors"] += 1
        if not deleted:
            commit.check()
        ctx.coordinator.assert_generation(ctx.lease.generation)
        if approval is None:
            ctx.build_manifest()
            data = ctx.load_manifest()
            if (
                remote_data
                and remote_version == 5
                and required_manifest_version(
                    data["memes"], data.get("collections", [])
                )
                == 6
            ):
                raise SyncError("本地分组已变化，请重新预览并确认升级远端索引。")
        else:
            data = {
                "version": local_version,
                "memes": list(local["memes"]),
                "collections": list(local.get("collections", [])),
            }
        names = {entry["filename"] for entry in data["memes"]}
        kept = [
            entry
            for name, entry in remote.items()
            if name not in names and name not in deleted
        ]
        manifest_file = cfg.data_dir / INDEX_FILENAME
        temporary = None
        try:
            if kept:
                data = transfer.merge_kept_manifest(
                    data,
                    kept,
                    remote_collections,
                    remote_version=remote_version,
                )
            else:
                data["version"] = required_manifest_version(
                    data["memes"], data.get("collections", [])
                )
            if kept or approval is not None or data["version"] != local.get("version"):
                fd, name = tempfile.mkstemp(
                    prefix=".remote-merged-", suffix=".json", dir=str(cfg.data_dir)
                )
                os.close(fd)
                temporary = Path(name)
                temporary.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                manifest_file = temporary
            if aggregated["uploaded"] or deleted:
                final_manifest_attempted = True
                if commit.cancelled:
                    _finish_snapshot(
                        ctx,
                        backend,
                        remote_index,
                        local,
                        remote,
                        aggregated["confirmed"],
                        deleted,
                        remote_collections,
                        remote_version=remote_version,
                    )
                    published = True
                else:
                    published = _finish_index(ctx, backend, manifest_file, remote_index)
            else:
                commit.check()
                published = backend.upload_file(manifest_file, remote_index)
            if not published:
                raise SyncError("远端 manifest 上传失败")
            result["committed"] = True
            final_manifest_committed = True
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        result["partial"] = bool(result["errors"] or result.get("removal_interrupted"))
        result["cancelled"] = bool(ctx.token.cancelled)
        result["final_manifest_committed"] = True
        result["heartbeat_manifest_committed"] = heartbeat_manifest_committed
        ctx.status.update(
            status=(
                "cancelled"
                if result["cancelled"]
                else "error" if result["errors"] else "done"
            ),
            progress=100,
            files_done=total,
            bytes_done=size,
            results=result,
            failed_items=failed,
        )
        completed = result
        return result
    except Exception as error:
        if preview:
            raise
        finish_error = None
        if (
            backend is not None
            and aggregated is not None
            and (
                not migration
                or deleted
                or not migration_overwrites.isdisjoint(aggregated["confirmed"])
            )
            and not final_manifest_committed
        ):
            try:
                if not final_manifest_attempted and (aggregated["uploaded"] or deleted):
                    _finish_snapshot(
                        ctx,
                        backend,
                        remote_index,
                        local,
                        remote,
                        aggregated["confirmed"],
                        deleted,
                        remote_collections,
                        remote_version=remote_version,
                    )
                    if ctx.token.cancelled:
                        final_manifest_committed = True
                    else:
                        heartbeat_manifest_committed = True
                elif not ctx.token.cancelled and (
                    aggregated["confirmed"] or aggregated["errors"] or deleted
                ):
                    ctx.lease.assert_generation()
                    published = transfer.publish_heartbeat(
                        backend,
                        remote_index,
                        local,
                        {
                            name: entry
                            for name, entry in remote.items()
                            if name not in deleted
                        },
                        aggregated["confirmed"],
                        cfg.data_dir,
                        remote_collections=remote_collections,
                        remote_version=remote_version,
                    )
                    heartbeat_manifest_committed |= published is True
            except Exception as failure:
                finish_error = failure
                logger.warning("收敛清单失败，保留原始同步错误", exc_info=True)
        ctx.status.update(
            status="cancelled" if ctx.token.cancelled else "error", error=str(error)
        )
        if aggregated and (aggregated["uploaded"] or deleted or approval is not None):
            failures = list(failed or aggregated["failed"])
            if not failures:
                failures.append(
                    {"filename": "", "status": "error", "error": str(error)}
                )
            if finish_error is not None:
                failures.append(
                    {"filename": "", "status": "error", "error": str(finish_error)}
                )
            elif final_manifest_attempted and not final_manifest_committed:
                failure = {"filename": "", "status": "error", "error": str(error)}
                if failure not in failures:
                    failures.append(failure)
            committed = bool(
                aggregated["uploaded"] or deleted or heartbeat_manifest_committed
            )
            partial = {
                "uploaded": aggregated["uploaded"],
                "skipped": aggregated["skipped"],
                "errors": max(1, aggregated["errors"]),
                "deleted": len(deleted),
                "failed_files": failures,
                "committed": committed,
                "partial": committed,
                "cancelled": bool(ctx.token.cancelled),
                "final_manifest_committed": final_manifest_committed,
                "heartbeat_manifest_committed": heartbeat_manifest_committed,
            }
            ctx.status.update(results=partial, failed_items=partial["failed_files"])
            completed = partial
            return partial
        raise
    finally:
        if backend is not None:
            try:
                close_backend(backend)
            except Exception:
                if completed is None:
                    raise
                completed["errors"] += 1
                completed["partial"] = True
                completed["failed_files"].append(
                    {"filename": "", "status": "error", "error": "连接关闭失败"}
                )
                ctx.status.update(
                    status="error",
                    results=completed,
                    failed_items=completed["failed_files"],
                )
