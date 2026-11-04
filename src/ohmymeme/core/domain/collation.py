"""名称自然排序键：数字段按整数，其余段按可选拼音转换后小写。"""

import re
from collections.abc import Callable, Sequence

_DIGIT_SPLIT = re.compile(r"(\d+)")

PinyinProvider = Callable[[str], Sequence[str]]


def natural_key(
    name: object, pinyin: PinyinProvider | None = None
) -> tuple[tuple[int, int | str], ...]:
    """返回可比较的自然排序键；pinyin 只由调用方注入，模块不依赖 pypinyin。"""
    key: list[tuple[int, int | str]] = []
    for part in _DIGIT_SPLIT.split(str(name)):
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part)))
            continue
        text = "".join(pinyin(part)).lower() if pinyin is not None else part.lower()
        key.append((1, text))
    return tuple(key)
