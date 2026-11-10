class ManifestFiles:
    # 单一实例只消费调用方提供的路径对象和原子发布能力。
    def __init__(self, assets, writer):
        self.assets = assets
        self.writer = writer

    def modified_time(self, filename, rel_path):
        path = self.assets.locate(filename, rel_path)
        if path is not None and path.exists():
            try:
                return str(int(path.stat().st_mtime))
            except OSError:
                pass
        return ""

    def publish(self, data):
        self.writer(self.assets.manifest_path, data)

    def read(self):
        path = self.assets.manifest_path
        return path.read_bytes() if path.exists() else None
