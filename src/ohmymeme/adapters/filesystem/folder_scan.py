import os
from pathlib import Path

from ohmymeme.domain.paths import is_delete_stage, is_safe_dir


class FolderScanner:
    def is_directory(self, root):
        return Path(root).is_dir()

    # 解析真实路径并限定在缓存根内。
    def relative_dir(self, root, cache_dir):
        try:
            relative = Path(root).resolve().relative_to(Path(cache_dir).resolve())
        except (OSError, ValueError):
            return None
        text = relative.as_posix()
        return "" if text == "." else text

    # 重建器使用完整目录快照；符号链接和非法目录计入跳过数。
    def snapshot(self, root):
        cache_dir = Path(root)
        if not cache_dir.is_dir():
            return None
        directories, files, errors = set(), {}, []
        skipped = 0
        for current, names, filenames in os.walk(cache_dir, onerror=errors.append):
            rel = self.relative_dir(current, cache_dir)
            if rel is None:
                skipped += 1
                continue
            kept = []
            for name in names:
                if not rel and is_delete_stage(name):
                    continue
                child = f"{rel}/{name}" if rel else name
                if (
                    name == "thumbnails"
                    or not is_safe_dir(child)
                    or os.path.islink(os.path.join(current, name))
                ):
                    skipped += 1
                else:
                    kept.append(name)
            names[:] = kept
            if not is_safe_dir(rel):
                skipped += 1
                continue
            directories.add(rel)
            for name in filenames:
                path = os.path.join(current, name)
                if os.path.islink(path):
                    skipped += 1
                else:
                    files.setdefault((rel, name), path)
        return directories, files, skipped + len(errors)

    # 导入候选逐项产出；沿用原扫描的扩展名及 GIF/WebP 优先规则。
    def import_candidates(self, root):
        cache_dir = Path(root)
        if not cache_dir.is_dir():
            return
        failures = []
        allowed = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
        for current, directories, files in os.walk(cache_dir, onerror=failures.append):
            rel = self.relative_dir(current, cache_dir)
            if rel is None or not is_safe_dir(rel):
                directories[:] = []
                continue
            directories[:] = [
                name
                for name in directories
                if name != "thumbnails"
                and is_safe_dir(f"{rel}/{name}" if rel else name)
                and not (Path(current) / name).is_symlink()
                and not (Path(current) / name).is_junction()
            ]
            # 同名 WebP 先处理；若已被隔离，再允许 GIF 在本轮进入扫描。
            for filename in sorted(
                files, key=lambda name: name.lower().endswith(".gif")
            ):
                path = Path(current) / filename
                extension = path.suffix.lower()
                if (
                    extension not in allowed
                    or path.is_symlink()
                    or not path.is_file()
                    or (extension == ".gif" and path.with_suffix(".webp").is_file())
                ):
                    continue
                yield path, filename, rel
        if failures:
            raise OSError(f"缓存扫描未完成（{len(failures)} 项）: {failures[0]}")
