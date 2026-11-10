import os


def scan_import_folder(folder):
    """按现有扩展名规则递归收集文件及原始名称。"""
    allowed = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
    files, names = [], []
    for root, _, filenames in os.walk(folder):
        for filename in sorted(filenames):
            name, ext = os.path.splitext(filename)
            if ext.lower() in allowed:
                files.append(os.path.join(root, filename))
                names.append(name)
    return files, names
