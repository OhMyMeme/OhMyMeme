import logging
import sqlite3

from ohmymeme.domain.paths import collection_rel_path

logger = logging.getLogger(__name__)


def converge_duplicate_names(db, mover):
    # 每组保留最小 ID，文件改名与数据库回滚由文件端口完成。
    renamed = skipped = 0
    for filename, entries in db.duplicate_filenames():
        for meme_id, rel_path, file_hash in entries[1:]:
            if mover.rename_duplicate(filename, meme_id, rel_path, file_hash):
                renamed += 1
            else:
                skipped += 1
    if renamed or skipped:
        logger.info("重名文件收敛完成: 重命名 %d 个，跳过 %d 个", renamed, skipped)
    return {"renamed": renamed, "skipped": skipped}


def converge_memberships(db, mover):
    # 以最早成员关系为准，文件移动成功后删除其他关系。
    grouped: dict[int, list[tuple[int, int]]] = {}
    for meme_id, collection_id, rowid in db.meme_memberships():
        grouped.setdefault(meme_id, []).append((rowid, collection_id))
    kept = moved = removed = failed = 0
    for meme_id, entries in grouped.items():
        if len(entries) < 2:
            continue
        entries.sort(key=lambda item: item[0])
        target = collection_rel_path(db.get_collections(), entries[0][1])
        if mover.move_meme(meme_id, target) is not None:
            failed += 1
            continue
        for _, collection_id in entries[1:]:
            try:
                db.remove_from_collection(meme_id, collection_id)
            except (OSError, sqlite3.Error):
                failed += 1
                continue
            removed += 1
        kept += 1
        moved += 1
    if kept or removed or failed:
        logger.info(
            "多对多成员收敛完成: 保留 %d，移动 %d，删除 %d，失败 %d",
            kept,
            moved,
            removed,
            failed,
        )
    return {"kept": kept, "moved": moved, "removed": removed, "failed": failed}
