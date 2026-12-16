import os
from pathlib import Path

from ohmymeme.domain.paths import is_delete_stage


def scan_import_folder(folder):
    """按现有扩展名规则递归收集文件及原始名称。"""
    allowed = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
    files, names = [], []
    if any(is_delete_stage(part) for part in Path(folder).resolve().parts):
        return files, names
    for root, directories, filenames in os.walk(folder):
        directories[:] = [name for name in directories if not is_delete_stage(name)]
        for filename in sorted(filenames):
            name, ext = os.path.splitext(filename)
            if ext.lower() in allowed:
                files.append(os.path.join(root, filename))
                names.append(name)
    return files, names
