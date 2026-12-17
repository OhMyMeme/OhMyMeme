"""远端同步索引清单维护。"""

import logging
import os
from collections import defaultdict

from ohmymeme.domain.collation import identity_key
from ohmymeme.domain.manifest import (
    ManifestService,
    ManifestValidationError,
    required_manifest_version,
)
from ohmymeme.domain.paths import is_safe_dir
from ohmymeme.ports.manifest import ManifestFilesPort, ManifestPersistencePort

logger = logging.getLogger(__name__)


def _derived_collection_ids(db):
    # 取目录派生分组 id；最小 db 端口未提供该能力时视为无派生分组
    reader = getattr(db, "derived_collection_ids", None)
    return set() if reader is None else set(reader())


def _build_collection_tree(
    db, by_parent, empty_ids, derived_ids, winners, parent_id=None
):
    items = []
    for cid, cname in by_parent.get(parent_id, ()):
        member_rows = db.search(collection_id=cid, limit=999999)
        filenames = list(
            dict.fromkeys(
                row["filename"]
                for row in member_rows
                if row["filename"] in winners
                and winners[row["filename"]] == row.get("id")
            )
        )
        children = _build_collection_tree(
            db, by_parent, empty_ids, derived_ids, winners, parent_id=cid
        )
        if not filenames and not children:
            if not member_rows and cid not in derived_ids:
                empty_ids.append(cid)
            continue
        item = {"name": cname, "filenames": filenames}
        if children:
            item["children"] = children
        items.append(item)
    return items


def write(data, files: ManifestFilesPort):
    # 格式校验后交由注入的原子发布能力处理。
    projection = ManifestService().parse_data(data)
    files.publish(projection.to_data())


def _row_dir(row):
    # 取行的相对目录，非法或缺失按根目录，保证 manifest 投影始终可校验
    value = row.get("rel_path") or ""
    return value if is_safe_dir(value) else ""


def _pick_deeper(candidate, current):
    # 同名多行时优先更深目录，其次更小 id，保证同一文件只声明一次且结果确定
    candidate_dir = _row_dir(candidate)
    current_dir = _row_dir(current)
    candidate_depth = len(candidate_dir.split("/")) if candidate_dir else 0
    current_depth = len(current_dir.split("/")) if current_dir else 0
    if candidate_depth != current_depth:
        return candidate_depth > current_depth
    candidate_id = candidate.get("id")
    current_id = current.get("id")
    if candidate_id is None or current_id is None:
        return False
    return candidate_id < current_id


def _guard_duplicate_names(order, selected):
    # 防御：重名收敛失败时同名多行只声明最深/最小 id 一条，避免远端扁平目录互相覆盖
    winners: dict[str, tuple[str, str]] = {}
    for key in order:
        name = identity_key(key[1])
        winner = winners.get(name)
        if winner is None:
            winners[name] = key
        elif _pick_deeper(selected[key], selected[winner]):
            winners[name] = key
    for key in order:
        if key != winners[identity_key(key[1])]:
            logger.warning("manifest 同名未收敛，仅声明一条: %s", key[1])
    return [key for key in order if key == winners[identity_key(key[1])]]


def build(db: ManifestPersistencePort, files: ManifestFilesPort, *, prune_empty=True):
    """从数据库重建完整索引并写入磁盘。"""
    if db is None or files is None:
        raise ValueError("db and files must be supplied together")
    rows = db.search(keyword="", tags=None, limit=999999)
    selected = {}
    order = []
    for row in rows:
        key = (_row_dir(row), row["filename"])
        current = selected.get(key)
        if current is None:
            selected[key] = row
            order.append(key)
        elif _pick_deeper(row, current):
            selected[key] = row
    memes = []
    order = _guard_duplicate_names(order, selected)
    mtimes = files.modified_times(order)
    for sort_order, key in enumerate(order):
        dir_path, filename = key
        row = selected[key]
        memes.append(
            {
                "filename": filename,
                "name": row.get("original_name", os.path.splitext(filename)[0]),
                "sha256": row.get("file_hash", ""),
                "file_size": row.get("file_size", 0),
                "mtime": mtimes.get(key, ""),
                "sort_order": sort_order,
                "dir": dir_path,
            }
        )
    empty_ids = []
    derived_ids = _derived_collection_ids(db)
    by_parent = defaultdict(list)
    for cid, name, parent_id, _ in db.get_collections():
        by_parent[parent_id].append((cid, name))
    winners = {key[1]: selected[key].get("id") for key in order}
    collections = _build_collection_tree(db, by_parent, empty_ids, derived_ids, winners)
    version = required_manifest_version(memes, collections)
    data = {"version": version, "memes": memes, "collections": collections}
    try:
        write(data, files)
        if prune_empty:
            for collection_id in empty_ids:
                db.delete_collection(collection_id)
        logger.debug(
            "manifest written: %d memes, %d collections", len(memes), len(collections)
        )
    except OSError:
        logger.exception("manifest write failed")
        raise
    return memes


def load(files: ManifestFilesPort):
    """加载索引文件，不存在时返回空结构。"""
    try:
        raw = files.read()
        if raw is None:
            return {"version": 5, "memes": [], "collections": []}
        return ManifestService().parse_json(raw).to_data()
    except (ManifestValidationError, OSError) as error:
        logger.warning("manifest load failed: %s", error)
        return {"version": 5, "memes": [], "collections": []}
