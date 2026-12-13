"""同步传输：独立连接、工作线程屏障及中间清单。"""

import json
import logging
import os
import tempfile
from pathlib import Path

from ohmymeme.domain.collation import identity_key
from ohmymeme.domain.manifest import ManifestService, ManifestValidationError

from . import plan
from .backends import SyncError, close_backend

logger = logging.getLogger(__name__)
TRANSFER_TIMEOUT = 1800


def download_index(ctx, token):
    # 每次下载使用独立连接，临时文件始终回收。
    token.check()
    fd, name = tempfile.mkstemp(
        prefix=".remote-index-", suffix=".json", dir=str(ctx.config.data_dir)
    )
    os.close(fd)
    temporary = Path(name)
    backend = None
    try:
        backend = ctx.backend_factory()
        backend.connect()
        token.check()
        path = plan._remote_root(ctx.config).rstrip("/") + "/" + plan.REMOTE_INDEX
        if not backend.file_exists(path):
            return None
        token.check()
        if not backend.download_file(path, temporary):
            raise SyncError("远端 manifest 下载失败")
        token.check()
        return (
            ManifestService()
            .parse_json(temporary.read_bytes(), strict_hash=True)
            .to_data()
        )
    except SyncError:
        raise
    except ManifestValidationError as error:
        if error.code == "unsupported_version":
            raise SyncError(
                "远端 manifest 版本不支持，请先离线迁移或从新版客户端 push"
            ) from error
        raise SyncError("远端 manifest 解析失败: %s" % error) from error
    except Exception as error:
        raise SyncError("远端 manifest 解析失败: %s" % error) from error
    finally:
        try:
            if backend is not None:
                close_backend(backend)
        finally:
            temporary.unlink(missing_ok=True)


def push_worker(ctx, token, entries, remote_root, remote_memes, rel_paths):
    # 已登记的 worker 必须在任何失败路径通知屏障。
    lease = ctx.lease
    try:
        ctx.coordinator.validate_lease(lease, owner_required=False)
        lease.assert_generation()
        token.check()
        backend = ctx.backend_factory()
        result = None
        try:
            backend.connect()
            result = {
                "uploaded": 0,
                "skipped": 0,
                "errors": 0,
                "bytes": 0,
                "failed": [],
                "confirmed": [],
            }
            try:
                for entry in entries:
                    token.check()
                    name = entry["filename"]
                    ctx.status.update(current_file=name)
                    local = ctx.locate_file(name, rel_paths.get(name, ""))
                    size = (
                        local.stat().st_size
                        if local is not None and local.exists()
                        else 0
                    )
                    remote = remote_memes.get(name)
                    path = (
                        remote_root.rstrip("/")
                        + "/"
                        + plan.REMOTE_MEME_DIR
                        + "/"
                        + name
                    )
                    if remote and remote.get("sha256") == entry["sha256"]:
                        try:
                            exists = backend.file_exists(path)
                        except Exception:
                            exists = False
                        if exists:
                            result["skipped"] += 1
                            result["confirmed"].append(name)
                            ctx.status.increment(files_add=1)
                            continue
                    if local is None or not local.exists():
                        result["errors"] += 1
                        result["failed"].append(
                            {
                                "filename": name,
                                "status": "error",
                                "error": "本地文件缺失",
                            }
                        )
                        ctx.status.increment(files_add=1)
                        continue
                    token.check()
                    backend.ensure_remote_dir(os.path.dirname(path))
                    token.check()
                    if backend.upload_file(local, path):
                        result["uploaded"] += 1
                        result["bytes"] += size
                        result["confirmed"].append(name)
                        ctx.status.increment(files_add=1, bytes_add=size)
                    else:
                        result["errors"] += 1
                        result["failed"].append(
                            {"filename": name, "status": "error", "error": "上传失败"}
                        )
                        ctx.status.increment(files_add=1)
                return result
            except Exception as error:
                logger.warning("push worker error: %s", error)
                done = result["uploaded"] + result["skipped"] + result["errors"]
                remaining = len(entries) - done
                if remaining:
                    result["errors"] += remaining
                    ctx.status.increment(files_add=remaining)
                    result["failed"].append(
                        {
                            "filename": "",
                            "status": "error",
                            "error": "%d 个文件因 worker 中断未处理" % remaining,
                        }
                    )
                return result
        finally:
            try:
                close_backend(backend)
            except Exception as error:
                if result is None or not entries:
                    raise
                logger.warning("push connection close failed: %s", error)
                result["errors"] += 1
                result["failed"].append(
                    {"filename": "", "status": "error", "error": "传输连接关闭失败"}
                )
    finally:
        lease.worker_done()


def heartbeat_data(local, remote_memes, confirmed, *, remote_collections=()):
    # 远端既有项原位更新，已确认的新增项按本地清单顺序追加。
    names = set(confirmed)
    confirmed_local = {
        entry["filename"]: entry
        for entry in local["memes"]
        if entry["filename"] in names
    }
    entries = [confirmed_local.get(name, entry) for name, entry in remote_memes.items()]
    entries.extend(
        entry for name, entry in confirmed_local.items() if name not in remote_memes
    )
    entries = [{**entry, "sort_order": i} for i, entry in enumerate(entries)]
    known = {entry["filename"] for entry in entries}

    collections = _merge_collections(
        _complete_groups(remote_collections, remote_memes.values()),
        _complete_groups(local.get("collections", []), local["memes"]),
        known,
        confirmed_local,
    )
    return (
        ManifestService()
        .parse_data({"version": 5, "memes": entries, "collections": collections})
        .to_data()
    )


def _complete_groups(collections, entries):
    # v5 允许只声明 dir，缺失的成员按下拉时的全局位置补齐。
    groups = {}
    roots = []

    def copy_groups(items, parent, target):
        # 为显式成员保留组内位置，不修改原清单。
        for item in items:
            path = (*parent, identity_key(item["name"]))
            group = {
                "name": item["name"],
                "filenames": list(item.get("filenames", [])),
                "children": [],
            }
            target.append(group)
            order = {name: i for i, name in enumerate(group["filenames"])}
            groups[path] = group, order
            copy_groups(item.get("children", []), path, group["children"])

    copy_groups(collections, (), roots)
    for index, entry in enumerate(entries):
        if not entry.get("dir"):
            continue
        path = ()
        target = roots
        for part in entry["dir"].split("/"):
            path = (*path, identity_key(part))
            if path not in groups:
                group = {"name": part, "filenames": [], "children": []}
                groups[path] = group, {}
                target.append(group)
            group, order = groups[path]
            target = group["children"]
        name = entry["filename"]
        if name not in order:
            group["filenames"].append(name)
            order[name] = index
    for group, order in groups.values():
        group["filenames"].sort(key=order.__getitem__)
    return roots


# 以远端组树为起点，只应用已确认条目的本地归属和已确认的删除。
def _merge_collections(remote, local, known, confirmed):
    remote_groups = {identity_key(group["name"]): group for group in remote}
    local_groups = {identity_key(group["name"]): group for group in local}
    merged = []
    for key in remote_groups | local_groups:
        remote_group = remote_groups.get(key, {})
        local_group = local_groups.get(key, {})
        local_members = local_group.get("filenames", [])
        local_names = set(local_members)
        filenames = [
            name
            for name in remote_group.get("filenames", [])
            if name in known and (name not in confirmed or name in local_names)
        ]
        retained = set(filenames)
        filenames.extend(
            name for name in local_members if name in confirmed and name not in retained
        )
        children = _merge_collections(
            remote_group.get("children", []),
            local_group.get("children", []),
            known,
            confirmed,
        )
        if filenames or children:
            group = {
                "name": (remote_group or local_group)["name"],
                "filenames": filenames,
            }
            if children:
                group["children"] = children
            merged.append(group)
    return merged


def publish_heartbeat(
    backend,
    remote_path,
    local,
    remote_memes,
    confirmed,
    data_dir,
    *,
    remote_collections=(),
):
    # 心跳失败不阻断传输，临时文件只由创建者回收。
    temporary = None
    try:
        data = heartbeat_data(
            local, remote_memes, confirmed, remote_collections=remote_collections
        )
        fd, name = tempfile.mkstemp(
            prefix=".manifest-heartbeat-", suffix=".json", dir=str(data_dir)
        )
        os.close(fd)
        temporary = Path(name)
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        if backend.upload_file(temporary, remote_path):
            return True
        logger.warning("manifest heartbeat upload failed")
    except (ManifestValidationError, OSError, SyncError) as error:
        logger.warning("manifest heartbeat failed: %s", error)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.warning(
                    "manifest heartbeat staging cleanup failed", exc_info=True
                )
    return False
