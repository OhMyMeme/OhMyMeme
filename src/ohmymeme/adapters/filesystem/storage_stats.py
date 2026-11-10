import os
from pathlib import Path


def storage_statistics(cache):
    """统计存储目录内的文件数量与字节数。"""
    count = total = 0
    try:
        if cache.exists():
            for root, dirs, files in os.walk(str(cache)):
                if "thumbnails" in dirs:
                    dirs.remove("thumbnails")
                for name in files:
                    count += 1
                    try:
                        total += (Path(root) / name).stat().st_size
                    except OSError:
                        pass
    except OSError:
        pass
    return count, total
