import shutil
from pathlib import Path


class Store:
    # 文件远端仅为隔离原型夹具，不访问任何真实网络或宿主图库。
    def __init__(self, root):
        self.root = Path(root).resolve()

    def _path(self, key):
        path = (self.root / key.lstrip("/")).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("remote key escaped fixture")
        return path

    def connect(self):
        self.root.mkdir(parents=True, exist_ok=True)

    def ensure_remote_dir(self, prefix):
        self._path(prefix).mkdir(parents=True, exist_ok=True)

    def upload_file(self, source, key):
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        return True

    def download_file(self, key, target):
        source = self._path(key)
        if not source.is_file():
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        return True

    def list_files(self, prefix):
        root = self._path(prefix)
        return (
            sorted(path.name for path in root.iterdir() if path.is_file())
            if root.is_dir()
            else []
        )

    def file_exists(self, key):
        return self._path(key).is_file()

    def delete_file(self, key):
        self._path(key).unlink(missing_ok=True)
        return True

    def test_connection(self):
        return True

    def clear_directory_cache(self):
        pass

    def close(self):
        pass


class Plugin:
    # 任意未知 ID 注册公共服务，不含具体云后端或宿主模块依赖。
    def register(self, registrar):
        registrar.service(
            "objects",
            lambda context, arguments: Store(context.settings["fixture_root"]),
        )


def create_plugin():
    return Plugin()
