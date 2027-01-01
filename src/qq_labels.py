"""QQ 单图备注与资源编号的区分。"""

import re
from pathlib import Path

_MACHINE = re.compile(
    r"(?:[a-f0-9]{8,}|[a-f0-9-]{32,}|(?:img|image|mmexport|qq图片|pic)?[\d_ .()-]+"
    r"|[a-z0-9_-]{28,}={0,2})",
    re.I,
)


# 用户的显式备注可为数字，不能仅靠正则否定它。
def label_for(path, remarks):
    path = Path(path)
    for key in (path.name, path.stem):
        value = remarks.get(key) or remarks.get(key.lower()) or remarks.get(key.upper())
        if isinstance(value, str) and value.strip():
            return value.strip()[:128]
    stem = path.stem.strip()
    if re.match(r"^(?:\d+_)?\[无名\]", stem):
        return ""
    marked = re.search(r"^(?:\d+_)?\[有名\](.+)__[\w-]+$", stem)
    if marked:
        return marked[1]
    if _MACHINE.fullmatch(stem) or re.search(r"[a-fA-F0-9]{16,}", stem):
        return ""
    return stem[:128]
