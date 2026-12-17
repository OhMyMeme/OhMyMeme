import logging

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
