from functools import lru_cache
from pathlib import Path
from stat import S_ISREG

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


class WebPAnimation:
    def __init__(self, assets):
        # 缓存绑定到单个资源库，只记录成功读取的文件版本。
        self._assets = assets
        self._read = lru_cache(maxsize=20_000)(self._read_header)

    def __call__(self, row):
        # 先用查询已取得的目录直连，避免对每个 WebP 额外查询数据库。
        path = self._assets.resolve(row.filename, row.rel_path)
        try:
            stat = self._file_stat(path)
            if stat is None:
                path = self._assets.locate(row.filename, row.rel_path)
                stat = self._file_stat(path)
            if stat is None:
                return False
            return self._read(
                path,
                row.file_hash,
                stat.st_dev,
                stat.st_ino,
                stat.st_size,
                stat.st_mtime_ns,
                stat.st_ctime_ns,
            )
        except (OSError, ValueError):
            return False

    @staticmethod
    def _file_stat(path):
        # 由同一次 stat 验证常规文件并取得替换检测所需的元数据。
        if path is None:
            return None
        try:
            stat = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        return stat if S_ISREG(stat.st_mode) else None

    @staticmethod
    def _read_header(path, *_file_version):
        # 扩展 WebP 的 VP8X 动画位与后续 ICC/ANIM 块的偏移无关。
        with path.open("rb") as source:
            header = source.read(30)
        if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
            chunk = header[12:16]
            if chunk == b"VP8X" and len(header) == 30:
                if header[16:20] == b"\x0a\x00\x00\x00":
                    return bool(header[20] & 0x02)
            if chunk in (b"VP8 ", b"VP8L") and len(header) > 20:
                return False
        raise ValueError("invalid_webp_header")
