import hashlib
import json
import logging
import os
import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from ohmymeme.domain.import_policy import is_supported_image
from ohmymeme.domain.paths import is_delete_stage, is_safe_dir, is_safe_filename


def _mounts():
    # Linux 上同一文件系统的绑定挂载不能只靠 st_dev 区分。
    if not sys.platform.startswith("linux"):
        return set()
    with open("/proc/self/mountinfo", "rb") as stream:
        return {
            os.fsdecode(
                line.split()[4].replace(b"\\040", b" ").replace(b"\\134", b"\\")
            )
            for line in stream
        }


def _check_headers(paths):
    # 已入库图片只读文件头，避免扫描时重复解码大图。
    for path in paths:
        with open(path, "rb", buffering=0) as source:
            if not is_supported_image(source.read(12)):
                raise RuntimeError("delete_foreign_file")


def snapshot(root, directory, registered=None, preview=False):
    # 预览读取图片头，提交复核目录项和未登记图片，暂存清理只对照清单。
    folders = []
    files = {}
    headers = []
    if not os.path.lexists(root):
        return folders, files
    mounts = _mounts()
    pending = [(root, "")]
    while pending:
        folder, rel = pending.pop()
        if (
            folder.is_symlink()
            or folder.is_junction()
            or str(folder) in mounts
            or folder.is_mount()
        ):
            raise RuntimeError("delete_unsafe_path")
        folders.append(rel)
        with os.scandir(folder) as children:
            for child in children:
                name = f"{rel}/{child.name}" if rel else child.name
                info = child.stat(follow_symlinks=False)
                if (
                    stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0)
                    & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    raise RuntimeError("delete_unsafe_path")
                if stat.S_ISDIR(info.st_mode):
                    if child.name.casefold() == "thumbnails" or not is_safe_dir(
                        f"{directory}/{name}"
                    ):
                        raise RuntimeError("delete_unsafe_path")
                    pending.append((Path(child.path), name))
                    continue
                if not stat.S_ISREG(info.st_mode) or not is_safe_filename(child.name):
                    raise RuntimeError("delete_foreign_file")
                if child.path in mounts:
                    raise RuntimeError("delete_unsafe_path")
                if preview and name in registered:
                    headers.append(child.path)
                elif registered is not None and name not in registered:
                    if Path(name).suffix.lower() not in {
                        ".png",
                        ".jpg",
                        ".jpeg",
                        ".gif",
                        ".webp",
                        ".bmp",
                    }:
                        raise RuntimeError("delete_foreign_file")
                    try:
                        with Image.open(
                            child.path, formats=["PNG", "JPEG", "GIF", "WEBP", "BMP"]
                        ):
                            pass
                    except (
                        Image.UnidentifiedImageError,
                        Image.DecompressionBombError,
                        ValueError,
                    ) as exc:
                        raise RuntimeError("delete_foreign_file") from exc
                files[name] = [info.st_size, info.st_mtime_ns, info.st_ino]
    if len(headers) < 64:
        _check_headers(headers)
    else:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for job in [pool.submit(_check_headers, headers[i::8]) for i in range(8)]:
                job.result()
    return sorted(folders), files


def fingerprint(record):
    # 确认绑定完整路径、媒体身份、目录结构和文件版本。
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


def stage_paths(root, record):
    # 清理凭据只能指向当前缓存根中的专用暂存目录。
    name = record["stage"]
    if (
        record["version"] not in (3, 4)
        or record["cache_root"] != str(root)
        or not is_delete_stage(name)
    ):
        raise RuntimeError("delete_journal_invalid")
    return root / name, f".ohmymeme-cleanup-{name[8:-4]}.json"


def purge(root, marker):
    # 只清理已确认且仍匹配的文件。异常退出时下次启动从剩余项继续。
    try:
        record = json.loads(marker.read_text(encoding="utf-8"))
        stage, expected = stage_paths(root, record)
        if marker.name != expected or marker.is_symlink():
            raise RuntimeError("delete_journal_invalid")
        folders, files = snapshot(stage, record["collection"]["path"])
        if not set(folders).issubset(record["folders"]) or any(
            record["files"].get(k) != v for k, v in files.items()
        ):
            raise RuntimeError("delete_stage_conflict")
        for name in files:
            (stage / name).unlink()
        for rel in reversed(folders):
            (stage / rel).rmdir()
        marker.unlink()
    except Exception:
        logging.getLogger(__name__).exception("分组暂存清理未完成，保留日志以便重试")
