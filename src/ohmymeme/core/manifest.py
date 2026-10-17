"""远端同步索引清单维护。"""

import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .assets import INDEX_FILENAME as _INDEX_FILENAME
from .assets import AssetPaths, is_safe_dir
from .config import get_config
from .database import get_db
from .manifest_format import ManifestService, ManifestValidationError

logger = logging.getLogger(__name__)
INDEX_FILENAME = _INDEX_FILENAME


def _assets():
    config = get_config()
    return AssetPaths(config.data_dir, config.cache_dir)


def _index_path():
    return _assets().manifest_path


def _derived_collection_ids(db):
    # 取目录派生分组 id；最小 db 端口未提供该能力时视为无派生分组
    reader = getattr(db, "derived_collection_ids", None)
    return set() if reader is None else set(reader())


def _build_collection_tree(db, parent_id=None, empty_ids=None, derived_ids=None):
    if empty_ids is None:
        empty_ids = []
    if derived_ids is None:
        derived_ids = set()
    raw = db.get_collections()
    items = []
    for cid, cname, pid, _ in raw:
        if pid != parent_id:
            continue
        member_rows = db.search(collection_id=cid, limit=999999)
        filenames = [mr["filename"] for mr in member_rows]
        children = _build_collection_tree(
            db, parent_id=cid, empty_ids=empty_ids, derived_ids=derived_ids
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


def _write(data, assets=None):
    # 在目标目录独占临时文件，失败仅回收本次写入的临时文件
    path = _index_path() if assets is None else assets.manifest_path
    tmp = None
    projection = ManifestService().parse_data(data)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
        ) as output:
            tmp = Path(output.name)
            json.dump(projection.to_data(), output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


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
    grouped: dict[str, list[tuple[str, str]]] = {}
    for key in order:
        grouped.setdefault(key[1], []).append(key)
    guarded = []
    warned = set()
    for key in order:
        peers = grouped[key[1]]
        if len(peers) == 1:
            guarded.append(key)
            continue
        winner = peers[0]
        for other in peers[1:]:
            if _pick_deeper(selected[other], selected[winner]):
                winner = other
        if key == winner:
            guarded.append(key)
        elif key[1] not in warned:
            warned.add(key[1])
            logger.warning("manifest 同名未收敛，仅声明一条: %s", key[1])
    return guarded


def build(db=None, assets=None):
    """从数据库重建完整索引并写入磁盘。"""
    if db is None and assets is None:
        db, assets = get_db(), _assets()
    elif db is None or assets is None:
        raise ValueError("db and assets must be supplied together")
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
    for sort_order, key in enumerate(_guard_duplicate_names(order, selected)):
        filename = key[1]
        row = selected[key]
        dir_path = _row_dir(row)
        file_path = assets.locate(filename, dir_path)
        mtime = ""
        if file_path is not None and file_path.exists():
            try:
                mtime = str(int(file_path.stat().st_mtime))
            except OSError:
                pass
        memes.append(
            {
                "filename": filename,
                "name": row.get("original_name", os.path.splitext(filename)[0]),
                "sha256": row.get("file_hash", ""),
                "file_size": row.get("file_size", 0),
                "mtime": mtime,
                "sort_order": sort_order,
                "dir": dir_path,
            }
        )
    empty_ids = []
    derived_ids = _derived_collection_ids(db)
    collections = _build_collection_tree(
        db, empty_ids=empty_ids, derived_ids=derived_ids
    )
    data = {"version": 4, "memes": memes, "collections": collections}
    try:
        _write(data, assets=assets)
        for collection_id in empty_ids:
            db.delete_collection(collection_id)
        logger.debug(
            "manifest written: %d memes, %d collections", len(memes), len(collections)
        )
    except OSError:
        logger.exception("manifest write failed")
        raise
    return memes


def load(assets=None):
    """加载索引文件，不存在时返回空结构。"""
    path = _index_path() if assets is None else assets.manifest_path
    if not path.exists():
        return {"version": 4, "memes": [], "collections": []}
    try:
        return ManifestService().parse_json(path.read_bytes()).to_data()
    except (ManifestValidationError, OSError) as error:
        logger.warning("manifest load failed: %s", error)
        return {"version": 4, "memes": [], "collections": []}
