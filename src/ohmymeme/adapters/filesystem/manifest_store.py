import os
from collections import defaultdict
from pathlib import Path

from ohmymeme.adapters.filesystem.media_locator import resolve_in
from ohmymeme.domain.paths import is_delete_stage


class ManifestFiles:
    # 单一实例只消费调用方提供的路径对象和原子发布能力。
    def __init__(self, assets, writer):
        self.assets = assets
        self.writer = writer

    def modified_times(self, files):
        # 每次发布独立取样。先按真实目录找，只有错位或缺失文件才遍历全树。
        root = self.assets.cache_dir
        scanned = {}

        def entries(directory):
            if directory not in scanned:
                try:
                    with os.scandir(directory) as children:
                        scanned[directory] = {
                            os.path.normcase(child.name): child for child in children
                        }
                except OSError:
                    scanned[directory] = {}
            return scanned[directory]

        mtimes = {}
        pending = defaultdict(list)
        for directory, filename in files:
            target = resolve_in(root, filename, directory)
            if target is None:
                continue
            key = (directory, filename)
            name = os.path.normcase(filename)
            entry = entries(target.parent).get(name)
            mtime = self._mtime(entry)
            if mtime is None:
                pending[name].append(key)
            else:
                mtimes[key] = mtime

        directories = [root]
        while pending and directories:
            directory = directories.pop()
            children = entries(directory)
            for name in pending.keys() & children.keys():
                mtime = self._mtime(children[name])
                if mtime is not None:
                    mtimes.update((key, mtime) for key in pending.pop(name))
            for child in reversed(children.values()):
                if directory == root and is_delete_stage(child.name):
                    continue
                try:
                    path = Path(child.path)
                    if child.is_dir(follow_symlinks=False) and not path.is_junction():
                        directories.append(path)
                except OSError:
                    continue
        return mtimes

    @staticmethod
    def _mtime(entry):
        # 空字符串代表找到文件但时间不可读取，None 才需要查找其他目录。
        if entry is None:
            return None
        try:
            if entry.is_file():
                return str(int(entry.stat().st_mtime))
        except OSError:
            return ""
        return None

    def publish(self, data):
        self.writer(self.assets.manifest_path, data)

    def read(self):
        path = self.assets.manifest_path
        return path.read_bytes() if path.exists() else None
