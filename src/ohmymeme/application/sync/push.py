"""本地清单向对象存储推送。"""

import json
import logging
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from ohmymeme.core.assets import locate_in
from ohmymeme.core.manifest import INDEX_FILENAME

from . import plan, transfer
from .backends import SyncError

logger = logging.getLogger(__name__)
PLAN_TIMEOUT = 300
COMMIT_TIMEOUT = 300
HEARTBEAT_INTERVAL = 5


def push(ctx, delete_remote=None):
    # 上层持有 mutation lease 并负责操作资源的准入与排空。
    planning = ctx.token.phase(PLAN_TIMEOUT)
    planning.check()
    cfg = ctx.config
    if delete_remote is None:
        delete_remote = cfg.get("sync_delete_remote", False)
    root = plan._remote_root(cfg)
    workers = max(1, min(8, int(cfg.get("sync_threads", 3))))
    local = ctx.load_manifest()
    if not local.get("memes"):
        ctx.build_manifest()
        local = ctx.load_manifest()
        if not local.get("memes"):
            raise SyncError("local manifest is empty, nothing to push")
    try:
        rows = ctx.database.get_all(0, 999999)
        paths = {row["filename"]: row.get("rel_path") or "" for row in rows}
    except Exception:
        paths = {}
    total = len(local["memes"])
    size = 0
    for entry in local["memes"]:
        planning.check()
        file = locate_in(
            cfg.cache_dir, entry["filename"], paths.get(entry["filename"], "")
        )
        if file is not None and file.exists():
            size += file.stat().st_size
    ctx.status.reset("upload", total, size)
    ctx.status.update(status="uploading", start_time=time.time())
    backend = None
    aggregated = None
    remote = {}
    deleted = set()
    try:
        planning.check()
        backend = ctx.backend_factory()
        backend.connect()
        planning.check()
        remote = plan._fetch_remote_memes(backend, root, cfg)
        planning.check()
        backend.ensure_remote_dir(root)
        local_idx = {entry["filename"]: entry for entry in local["memes"]}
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
        ctx.lease.start_workers(len(chunks))
        heartbeat_at = time.monotonic()
        with ThreadPoolExecutor(max_workers=len(chunks)) as executor:
            futures = {
                executor.submit(
                    transfer.push_worker,
                    ctx,
                    token,
                    chunk,
                    root,
                    cfg.cache_dir,
                    remote,
                    paths,
                ): chunk
                for chunk in chunks
            }
            for future in as_completed(futures):
                try:
                    result = future.result()
                except Exception as error:
                    count = len(futures[future])
                    aggregated["errors"] += count
                    aggregated["failed"].append(
                        {"filename": "", "status": "error", "error": "传输连接失败"}
                    )
                    logger.warning("push connection failed: %s", error)
                    ctx.status.increment(files_add=count)
                    continue
                for key in ("uploaded", "skipped", "errors", "bytes"):
                    aggregated[key] += result[key]
                for key in ("failed", "confirmed"):
                    aggregated[key].extend(result[key])
                if time.monotonic() - heartbeat_at >= HEARTBEAT_INTERVAL:
                    ctx.lease.assert_generation()
                    transfer.publish_heartbeat(
                        backend,
                        root.rstrip("/") + "/" + plan.REMOTE_INDEX,
                        local,
                        remote,
                        aggregated["confirmed"],
                        cfg.data_dir,
                    )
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
        if delete_remote:
            for name in remote:
                if commit.cancelled or commit.expired:
                    result["removal_interrupted"] = True
                    break
                if name in local_idx:
                    continue
                path = root.rstrip("/") + "/" + plan.REMOTE_MEME_DIR + "/" + name
                if backend.delete_file(path):
                    deleted.add(name)
                    result["deleted"] += 1
                    continue
                unknown = False
                try:
                    still = backend.file_exists(path)
                except Exception:
                    still, unknown = True, True
                if not still:
                    deleted.add(name)
                    result["deleted"] += 1
                else:
                    failed.append(
                        {
                            "filename": name,
                            "status": "unknown" if unknown else "error",
                            "error": (
                                "删除结果不确定，将在下次同步复核"
                                if unknown
                                else "远端删除失败（文件仍存在）"
                            ),
                        }
                    )
        if not deleted:
            commit.check()
        ctx.coordinator.assert_generation(ctx.lease.generation)
        ctx.build_manifest()
        data = ctx.load_manifest()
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
                data["memes"] = [
                    {**entry, "sort_order": i}
                    for i, entry in enumerate([*data["memes"], *kept])
                ]
                fd, name = tempfile.mkstemp(
                    prefix=".remote-merged-", suffix=".json", dir=str(cfg.data_dir)
                )
                os.close(fd)
                temporary = Path(name)
                temporary.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                manifest_file = temporary
            if not deleted:
                commit.check()
            if not backend.upload_file(
                manifest_file, root.rstrip("/") + "/" + plan.REMOTE_INDEX
            ):
                raise SyncError("远端 manifest 上传失败")
            result["committed"] = True
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        ctx.status.update(
            status="done",
            progress=100,
            files_done=total,
            bytes_done=size,
            results=result,
            failed_items=failed,
        )
        return result
    except Exception as error:
        if (
            backend is not None
            and aggregated is not None
            and (aggregated["confirmed"] or aggregated["errors"] or deleted)
        ):
            # 已发生的远端变更必须先尝试收敛清单，不能被取消检查跳过。
            ctx.lease.assert_generation()
            transfer.publish_heartbeat(
                backend,
                root.rstrip("/") + "/" + plan.REMOTE_INDEX,
                local,
                {name: entry for name, entry in remote.items() if name not in deleted},
                aggregated["confirmed"],
                cfg.data_dir,
            )
        ctx.status.update(
            status="cancelled" if ctx.token.cancelled else "error", error=str(error)
        )
        raise
    finally:
        if backend is not None:
            backend.close()
