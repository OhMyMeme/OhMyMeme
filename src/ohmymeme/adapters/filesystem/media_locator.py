import os
from functools import lru_cache
from pathlib import Path
from stat import S_ISREG

from PIL import Image

from ohmymeme.domain.paths import is_delete_stage, is_safe_dir, is_safe_filename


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
    return _locate_nested(root, filename)


def _locate_nested(root, filename):
    # 方括号是合法文件名字符，递归回退时按字面量匹配。
    expected = os.path.normcase(filename)
    for directory, subdirs, files in root.walk():
        if directory == root:
            subdirs[:] = [name for name in subdirs if not is_delete_stage(name)]
        for name in files:
            if os.path.normcase(name) == expected:
                candidate = directory / name
                if candidate.is_file():
                    return candidate
    return None


def media_file_version(path):
    # 保留替换和原位写入都会改变的文件标识，便于重扫时丢弃旧识别结果。
    if path is None:
        return None
    try:
        info = path.lstat()
    except OSError:
        return None
    if not S_ISREG(info.st_mode):
        return None
    return (
        f"{info.st_dev}:{info.st_ino}:{info.st_size}:"
        f"{info.st_mtime_ns}:{info.st_ctime_ns}"
    )


class AnimationHeader:
    _CACHE_SIZE = 20_000

    def __init__(self, assets):
        # 缓存绑定到单个资源库，只记录成功读取的文件版本。
        self._assets = assets
        self._fallback_paths = {}
        self._read = lru_cache(maxsize=self._CACHE_SIZE)(self._read_header)

    def __call__(self, row):
        # 先用查询已取得的目录直连，避免为每张图片额外查询数据库。
        root = self._assets.cache_dir
        if not is_safe_filename(row.filename):
            return False
        rel_path = row.rel_path if is_safe_dir(row.rel_path) else ""
        path = root / rel_path / row.filename
        try:
            stat = self._file_stat(path)
            if stat is None:
                path, stat = self._find_fallback(root, row.filename, rel_path)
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
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            return False

    def _find_fallback(self, root, filename, rel_path):
        # 先核验根目录文件，再按当前存储根和目录身份复用递归命中。
        if rel_path:
            direct = root / filename
            stat = self._file_stat(direct)
            if stat is not None:
                return direct, stat
        key = (root, rel_path, filename)
        cached = self._fallback_paths.get(key)
        stat = self._file_stat(cached)
        if stat is not None:
            return cached, stat

        self._fallback_paths.pop(key, None)
        path = _locate_nested(root, filename)
        stat = self._file_stat(path)
        if stat is not None:
            if len(self._fallback_paths) >= self._CACHE_SIZE:
                self._fallback_paths.clear()
            self._fallback_paths[key] = path
        return path, stat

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
        # 旧图库未标记的 PNG 只读帧数，不解码像素，默认预览帧不参与播放。
        if path.suffix.lower() == ".png":
            with Image.open(path, formats=["PNG"]) as image:
                return image.n_frames > (2 if image.info.get("default_image") else 1)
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
