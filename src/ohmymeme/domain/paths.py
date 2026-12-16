"""缓存路径规则的单一来源：文件名和相对目录。"""

import re

_DELETE_STAGE = re.compile(r"\.delete-[0-9a-f]{32}\.tmp")
_MAX_DIR_SEGMENT = 64
_MAX_DIR_LENGTH = 255

_RESERVED_WINDOWS_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)


def is_delete_stage(name):
    # 精确识别删除事务的暂存目录名。
    return isinstance(name, str) and _DELETE_STAGE.fullmatch(name) is not None


def is_safe_filename(name: object) -> bool:
    return (
        isinstance(name, str)
        and bool(name)
        and name not in (".", "..")
        and not name.startswith((".", "/", "\\", "~", ".."))
        and "/" not in name
        and "\\" not in name
        and not name.endswith((".", " "))
        and not any(character in name for character in ':*?"<>|')
        and not _has_control_characters(name)
        and not _has_reserved_stem(name)
    )


def _has_control_characters(value: str) -> bool:
    # 控制字符在 Windows 与多数文件系统上不可移植
    return any(ord(character) < 32 or ord(character) == 127 for character in value)


def _has_reserved_stem(name: str) -> bool:
    # Windows 保留名与扩展名无关，按首个点之前的部分判定
    return name.split(".", 1)[0].upper() in _RESERVED_WINDOWS_NAMES


def is_portable_filename(name: object) -> bool:
    """写入与读取使用同一可移植文件名规则。"""
    return is_safe_filename(name)


def is_safe_dir(value: object) -> bool:
    # 校验相对缓存根的 POSIX 目录串：空串为根，逐段拒绝越界与非法内容
    if not isinstance(value, str):
        return False
    if value == "":
        return True
    if len(value) > _MAX_DIR_LENGTH or value.startswith("/") or value.endswith("/"):
        return False
    if "\\" in value:
        return False
    for segment in value.split("/"):
        if not segment or len(segment) > _MAX_DIR_SEGMENT:
            return False
        if not is_portable_filename(segment):
            return False
    return True


def is_safe_relative_dir(rel: object) -> bool:
    """写入与迁移使用的 POSIX 相对目录规则，空串为根。"""
    if not isinstance(rel, str):
        return False
    if rel == "":
        return True
    if (
        len(rel) > _MAX_DIR_LENGTH
        or rel.startswith("/")
        or rel.endswith("/")
        or "\\" in rel
    ):
        return False
    for segment in rel.split("/"):
        if not segment or len(segment) > _MAX_DIR_SEGMENT:
            return False
        if segment in (".", "..") or segment.startswith("."):
            return False
        if not is_portable_filename(segment):
            return False
    return True


def is_valid_group_name(name) -> bool:
    # 分组名必须是合法单段目录，保留缩略图目录除外。
    return (
        isinstance(name, str)
        and bool(name)
        and "/" not in name
        and name != "thumbnails"
        and is_safe_dir(name)
    )


def collection_rel_path(records, collection_id) -> str:
    # 按记录中的父子关系投影目录路径，循环时停止。
    names = {cid: name for cid, name, _parent, _order in records}
    parents = {cid: parent for cid, _name, parent, _order in records}
    parts = []
    current = collection_id
    seen = set()
    while current is not None and current in names and current not in seen:
        seen.add(current)
        parts.append(names[current])
        current = parents.get(current)
    return "/".join(reversed(parts))
