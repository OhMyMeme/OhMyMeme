from ohmymeme.domain.manifest import INDEX_FILENAME


def cleanup_stale_temp_files(data_dir):
    # 只清理显式数据根内本宿主拥有的同步临时文件，不递归或触碰恢复日志。
    count = 0
    if not data_dir.exists():
        return count
    for path in data_dir.iterdir():
        name = path.name
        owned = (
            name.startswith((".remote-index-", ".remote-merged-"))
            and name.endswith(".json")
        ) or (name.startswith(INDEX_FILENAME + ".") and name.endswith(".tmp"))
        if path.is_file() and owned:
            try:
                path.unlink()
                count += 1
            except OSError:
                pass
    return count
