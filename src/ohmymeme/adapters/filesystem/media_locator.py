from pathlib import Path

from ohmymeme.domain.paths import is_safe_dir, is_safe_filename


def resolve_in(cache_dir: str | Path, filename: str, rel_path: str = "") -> Path | None:
    # 拼接受校验的物理路径。
    if not is_safe_filename(filename) or not is_safe_dir(rel_path):
        return None
    root = Path(cache_dir)
    return root / rel_path / filename if rel_path else root / filename


def locate_in(cache_dir: str | Path, filename: str, rel_path: str = "") -> Path | None:
    # 先直接查找，再按既有策略递归回退。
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
