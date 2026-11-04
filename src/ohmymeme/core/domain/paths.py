"""缓存路径规则的单一来源：文件名、相对目录与路径定位。"""

from pathlib import Path

_MAX_DIR_SEGMENT = 64
_MAX_DIR_LENGTH = 255

_RESERVED_WINDOWS_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)


def is_safe_filename(name: object) -> bool:
    return (
        isinstance(name, str)
        and bool(name)
        and name not in (".", "..")
        and not name.startswith((".", "/", "\\", "~", ".."))
        and "/" not in name
        and "\\" not in name
    )


def _has_control_characters(value: str) -> bool:
    # 控制字符在 Windows 与多数文件系统上不可移植
    return any(ord(character) < 32 or ord(character) == 127 for character in value)


def _has_reserved_stem(name: str) -> bool:
    # Windows 保留名与扩展名无关，按首个点之前的部分判定
    return name.split(".", 1)[0].upper() in _RESERVED_WINDOWS_NAMES


def is_portable_filename(name: object) -> bool:
    """写入与迁移使用的可移植文件名规则，不替代既有读取准入。"""
    if not isinstance(name, str) or not is_safe_filename(name):
        return False
    if name.endswith((".", " ")):
        return False
    if ":" in name:
        return False
    if _has_control_characters(name):
        return False
    return not _has_reserved_stem(name)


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
        if segment in (".", "..") or segment.startswith("."):
            return False
        if ":" in segment:
            return False
        if _has_control_characters(segment):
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


def resolve_in(cache_dir: str | Path, filename: str, rel_path: str = "") -> Path | None:
    # 唯一解析入口：basename 与相对目录均须通过安全检查，非法返回 None
    if not is_safe_filename(filename) or not is_safe_dir(rel_path):
        return None
    root = Path(cache_dir)
    return root / rel_path / filename if rel_path else root / filename


def locate_in(cache_dir: str | Path, filename: str, rel_path: str = "") -> Path | None:
    # 先按 rel_path 直连，失败再递归查找，保持渲染侧历史兜底
    if not is_safe_filename(filename):
        return None
    direct = resolve_in(cache_dir, filename, rel_path)
    if direct is not None and direct.is_file():
        return direct
    root = Path(cache_dir)
    fallback = root / filename
    if rel_path and fallback.is_file():
        return fallback
    for candidate in root.rglob(filename):
        if candidate.is_file():
            return candidate
    return None
