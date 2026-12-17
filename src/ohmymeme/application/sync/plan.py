"""同步差异、安全文件名和远端路径规划。"""

import hashlib
import hmac
import json
import os
import tempfile
from pathlib import Path

from ohmymeme.domain.collation import identity_key
from ohmymeme.domain.manifest import (
    INDEX_FILENAME,
    ManifestService,
    ManifestValidationError,
    strict_json_parse,
)
from ohmymeme.domain.paths import is_safe_dir, is_safe_filename

from .backends import SyncError

REMOTE_INDEX = INDEX_FILENAME
REMOTE_MEME_DIR = "memes"


def _chunk_list(lst, n):
    """将列表均匀分成 n 个块"""
    if n < 1 or not lst:
        return [lst] if lst else []
    k, m = divmod(len(lst), n)
    return [lst[i * k + min(i, m) : (i + 1) * k + min(i + 1, m)] for i in range(n)]


def _remote_root(cfg) -> str:
    # 图库只定义逻辑 namespace，底层存储 prefix 由服务自行处理。
    return ""


def _safe_remote_fname(name: str) -> bool:
    """校验远端 manifest 中的文件名，拒绝路径穿越与绝对路径"""
    return is_safe_filename(name)


def _safe_remote_dir(name: str) -> bool:
    """校验远端 manifest 中的目录串，拒绝越界、绝对路径与非法段"""
    return is_safe_dir(name)


def _fetch_remote_memes(bk, remote_root, config):
    """下载远端 manifest 并返回 {filename: entry} 字典（无 manifest 返回 {}）"""
    return index_memes(fetch_push_index(bk, remote_root, config))


def index_memes(data):
    # 仅保留合法索引条目，供预览和推送共用。
    return {
        entry["filename"]: entry
        for entry in (data or {}).get("memes", [])
        if _safe_remote_fname(entry.get("filename", ""))
        and _safe_remote_dir(entry.get("dir", ""))
    }


def fetch_push_index(
    bk,
    remote_root,
    config,
    *,
    verify_missing=False,
    required=False,
    migration=None,
    target_version=None,
):
    # 推送预览需要保留完整规范清单，包括分组和排序。
    cfg = config
    remote_path = remote_root.rstrip("/") + "/" + REMOTE_INDEX
    if not required and not bk.file_exists(remote_path):
        if not verify_missing:
            return None
        try:
            root_files = bk.list_files(remote_root or "/")
        except Exception as error:
            raise SyncError("无法确认远端索引是否存在，请检查目录读取权限") from error
        if identity_key(REMOTE_INDEX) not in {
            identity_key(name) for name in root_files
        }:
            return None
    fd, tmp_name = tempfile.mkstemp(
        prefix=".remote-index-", suffix=".json", dir=str(cfg.data_dir)
    )
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        if not bk.download_file(remote_path, tmp):
            raise SyncError("远端 manifest 下载失败")
        raw_bytes = tmp.read_bytes()
        if required:
            return ManifestService().parse_json(raw_bytes, strict_hash=True).to_data()
        return _parse_push_index(raw_bytes, migration, target_version=target_version)
    except SyncError as error:
        if required:
            raise SyncError(
                "无法读取有效的远端索引，请先完成同步建立或修复索引"
            ) from error
        raise
    except (ManifestValidationError, OSError, UnicodeDecodeError) as e:
        if required:
            raise SyncError("远端索引无效，请修复索引后重新扫描") from e
        raise SyncError("远端 manifest 解析失败: %s" % e)
    finally:
        if tmp.exists():
            tmp.unlink()


def _parse_push_index(raw, migration=None, *, target_version=None):
    # 仅上传计划允许迁移旧清单，普通读取支持 v5 与 v6。
    try:
        data = strict_json_parse(raw)
    except (ValueError, UnicodeDecodeError) as error:
        raise ManifestValidationError("invalid_json") from error
    version = data.get("version") if isinstance(data, dict) else None
    if isinstance(data, dict) and (
        type(version) is not int or version not in (2, 3, 4, 5, 6)
    ):
        label = f"v{version}" if type(version) is int else "缺少有效的版本号"
        raise SyncError(
            f"远端索引{label}，支持迁移 v2 至 v4 或读取 v5/v6。请核对 meme-index.json。"
        )
    if version in (2, 3, 4):
        if version < 4 and migration is None:
            raise SyncError(f"远端索引为 v{version}，请先手动上传并确认升级。")
        if not isinstance(data.get("memes"), list):
            raise ManifestValidationError("memes_not_list")
        data = {**data, "version": 5}
        dirs = _remote_dir_map(data)
        for index, entry in enumerate(data["memes"]):
            if not isinstance(entry, dict):
                raise ManifestValidationError("entry_not_object")
            name = entry.get("filename")
            if not isinstance(name, str):
                raise ManifestValidationError("unsafe_filename")
            entry.setdefault("dir", dirs.get(name, ""))
            if version < 4:
                entry.setdefault("sort_order", index)
        if migration is not None:
            digest = hashlib.sha256(raw).hexdigest()
            migration.update(
                version=version, raw=raw, filename=f"v{version}-{digest}.json"
            )
    elif version == 5 and target_version == 6 and migration is not None:
        digest = hashlib.sha256(raw).hexdigest()
        migration.update(version=5, raw=raw, filename=f"v5-{digest}.json")
    return ManifestService().parse_data(data, strict_hash=True).to_data()


def backup_remote_index(config, migration):
    # 保留原始字节，包括 v5 不投影的旧标签和收藏。
    directory = config.data_dir / "sync-index-backups"
    try:
        directory.mkdir(exist_ok=True)
        stream = tempfile.NamedTemporaryFile(dir=directory, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                stream.write(migration["raw"])
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(directory / migration["filename"])
        finally:
            temporary.unlink(missing_ok=True)
    except OSError as error:
        raise SyncError(
            "无法备份旧版远端索引，已停止上传。请检查本地数据目录权限和空间。"
        ) from error


def scope_digest(key, *values):
    # 摘要绑定私有连接参数与计划，前端只收到不透明确认值。
    payload = json.dumps(values, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def pull_deletions(local, remote, remove_local):
    # 以可移植文件名比较两端，保留本地条目的目录和内容哈希。
    remote_keys = {identity_key(name) for name in index_memes(remote)}
    return {
        name: entry
        for name, entry in index_memes(local).items()
        if remove_local and identity_key(name) not in remote_keys
    }


def check_push_names(src, dst):
    # 不区分大小写的存储可能让删除别名同时删除刚上传的原图。
    remote_by_identity = {identity_key(name): name for name in dst}
    if any(remote_by_identity.get(identity_key(name), name) != name for name in src):
        raise SyncError("远端索引含同身份但拼写不同的文件，请先下载并复核文件名")


def transfer_scope(
    ctx, direction, option, local, remote, replacements=(), *, local_removals=()
):
    # 实际执行与预览使用同一删除集合；下载会替换匹配名称的本地原件。
    source, target = (local, remote) if direction == "push" else (remote, local)
    src, dst = index_memes(source), index_memes(target)
    if direction == "pull":
        deleted = sorted(local_removals)
        replaced = replacements
    else:
        check_push_names(src, dst)
        deleted = sorted(dst.keys() - src.keys()) if option else []
        replaced = sorted(
            set(replacements)
            | {
                name
                for name in src.keys() & dst.keys()
                if src[name]["sha256"] != dst[name]["sha256"]
            }
        )
    return {
        "direction": direction,
        "target": ctx.target_label,
        "transfer_candidates": len(src),
        "delete_count": len(deleted),
        "replace_count": len(replaced),
        "approval": scope_digest(
            ctx.scope_key,
            ctx.target,
            str(ctx.config.cache_dir),
            direction,
            option,
            local,
            remote,
            local_removals if direction == "pull" else deleted,
            replaced,
        ),
    }, deleted


def validate_scope(approval, expected, retry):
    # 必须在实际写入操作的租约中核对。
    if not hmac.compare_digest(approval.encode("utf-8"), expected.encode("ascii")):
        raise SyncError(retry)


def _collection_members(entries, path=(), depth=0, output=None):
    """递归收集 collections 树中每个文件名的分组路径与层级"""
    if output is None:
        output = []
    if not isinstance(entries, list):
        return output
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        current = path + (name,)
        current_depth = depth + 1
        filenames = entry.get("filenames", [])
        if isinstance(filenames, list):
            for filename in filenames:
                output.append((filename, current, current_depth))
        _collection_members(entry.get("children", []), current, current_depth, output)
    return output


def _remote_dir_map(remote_data: dict) -> dict:
    """解析 pull 落盘目录：meme.dir 优先，缺省按分组深度推导，同名取最深路径"""
    dirs = {}
    depths = {}
    declared = set()
    for entry in remote_data.get("memes", []):
        if not isinstance(entry, dict):
            continue
        filename = entry.get("filename", "")
        if not _safe_remote_fname(filename):
            continue
        value = entry.get("dir", "")
        if "dir" in entry and _safe_remote_dir(value):
            dirs[filename] = value
            depths[filename] = len(value.split("/"))
            declared.add(filename)
    for filename, path, depth in _collection_members(
        remote_data.get("collections", [])
    ):
        if not _safe_remote_fname(filename) or filename in declared:
            continue
        candidate = "/".join(path)
        if not _safe_remote_dir(candidate):
            continue
        if depth <= depths.get(filename, 0):
            continue
        dirs[filename] = candidate
        depths[filename] = depth
    return dirs


def _with_remote_dirs(data: dict) -> dict:
    """为 pull 数据补齐每个 meme 的落盘目录，供提交阶段按目录落盘"""
    dirs = _remote_dir_map(data)
    memes = [
        {**entry, "dir": dirs.get(entry.get("filename", ""), "")}
        for entry in data.get("memes", [])
        if isinstance(entry, dict)
    ]
    return {**data, "memes": memes}


def _apply_remote_collections(remote_data: dict, db):
    # 并集创建远端分组；成员按最深分组唯一归属，同一文件名只加入层级最深的分组
    best = {}

    def walk(entries, parent_id, depth):
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if not isinstance(name, str):
                continue
            collection_id = db.create_collection(name, parent_id)
            if collection_id < 0:
                continue
            current_depth = depth + 1
            filenames = entry.get("filenames", [])
            if isinstance(filenames, list):
                for filename in filenames:
                    if not _safe_remote_fname(filename):
                        continue
                    current = best.get(filename)
                    if current is None or current_depth > current[0]:
                        best[filename] = (current_depth, collection_id)
            walk(entry.get("children", []), collection_id, current_depth)

    walk(remote_data.get("collections", []), None, 0)
    for filename, (_depth, collection_id) in best.items():
        row = db.get_by_filename(filename)
        if row:
            db.add_to_collection(row["id"], collection_id)


def _apply_remote_order(remote_data: dict, db):
    """按远端 manifest 的 memes 顺序更新本地 sort_order，保留云端排序"""
    ordered_ids = []
    for m in remote_data.get("memes", []):
        if not isinstance(m, dict):
            continue
        fname = m.get("filename", "")
        if not _safe_remote_fname(fname):
            continue
        row = db.get_by_filename(fname)
        if row:
            ordered_ids.append(row["id"])
    if ordered_ids:
        db.reorder_memes(ordered_ids)


def _apply_remote_metadata(remote_data: dict, db):
    projection = ManifestService().parse_data(remote_data, strict_hash=True)
    db.apply_remote_metadata(projection.to_data())


def _apply_remote_pull_metadata(remote_data: dict, db):
    projection = ManifestService().parse_data(remote_data, strict_hash=True)
    db.apply_remote_pull_metadata(projection.to_data())


def list_remote_orphans(bk, remote_root, config) -> list:
    """只从成功读取的 v5 索引和真实远端文件清单确定孤儿。"""
    remote_path = remote_root.rstrip("/") + "/" + REMOTE_MEME_DIR
    index = index_memes(fetch_push_index(bk, remote_root, config, required=True))
    indexed = {identity_key(name) for name in index}
    try:
        remote_files = bk.list_files(remote_path)
    except Exception as error:
        raise SyncError("无法枚举云端文件，请检查远端读取权限后重新扫描") from error
    return sorted(
        {
            name
            for name in remote_files
            if _safe_remote_fname(name) and identity_key(name) not in indexed
        }
    )
