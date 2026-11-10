import hashlib
import io
import json
from copy import deepcopy
from pathlib import Path

from ohmymeme_plugin_sdk import PluginContext
from PIL import Image


def png(width=2, height=2):
    # 真实可解码图片，非法图片用例不能靠魔数伪装通过。
    data = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(data, "PNG")
    return data.getvalue()


class Context(PluginContext):
    # 仅模拟公共 SDK2 service，不 import 宿主或真实图库实现。
    def __init__(self, root, cancelled=None, settings=None):
        self.workspace = Path(root)
        self.workspace.mkdir(exist_ok=True)
        self.settings = {"port": 17852, "secret": "fixture-secret", "hostname": "fixture"}
        self.settings.update(settings or {})
        self.events, self.calls, self.imports = [], [], []
        self.handlers = {}
        self.files = {"one.png": png()}
        self.snapshot = {"version": 4, "memes": []}
        self.assets = {}
        self.import_result = {"imported_ids": [101], "rejected": 0}
        self.projection = {
            "base": {"theme": "dark", "profile": {"display_name": "desktop"}},
            "plugins": {
                "example.adapter": {"port": 9000, "credentials": {"key": "key"}},
                "transport.lan": {"port": 17852, "secret": "connection-secret"},
            },
            "mappings": [
                {"plugin_id": "example.adapter", "source": "old_port",
                 "target": "port", "secret": False},
                {"plugin_id": "example.adapter", "source": "old_key",
                 "target": "credentials.key", "secret": True},
                {"plugin_id": "transport.lan", "source": "lan_port",
                 "target": "port", "secret": False},
                {"plugin_id": "transport.lan", "source": "lan_secret",
                 "target": "secret", "secret": True},
            ],
        }
        super().__init__(
            "fixture-task", self.dispatch, report=self.events.append,
            cancelled=cancelled,
            uses=("library@1", "library.import@1", "settings.transfer@1",
                  "config@1", "dialog@1"),
        )

    def dispatch(self, service, method, arguments, timeout=None):
        # 所有文件均为工作区假数据，回调也校验相对路径。
        self.calls.append((service, method, deepcopy(arguments)))
        handler = self.handlers.get((service, method))
        if handler:
            return handler(arguments, timeout)
        if service == "dialog@1":
            return {"approved": True}
        if service == "config@1":
            for key, value in arguments.get("patch", {}).items():
                if key != "secret":
                    self.settings[key] = value
                elif value["operation"] == "set":
                    self.settings[key] = value["value"]
                elif value["operation"] == "clear":
                    self.settings[key] = ""
            return deepcopy(self.settings)
        if service == "settings.transfer@1":
            if method == "apply":
                assert "approved" not in arguments
                return {"ok": True}
            result = deepcopy(self.projection)
            if not arguments["include_secrets"]:
                for mapping in result["mappings"]:
                    if mapping["secret"]:
                        obj = result["plugins"][mapping["plugin_id"]]
                        path = mapping["target"].split(".")
                        for part in path[:-1]:
                            obj = obj[part]
                        obj.pop(path[-1], None)
            return result
        if service == "library@1":
            if method == "describe":
                return {"assets": [
                    self.assets[item] for item in arguments["ids"]
                    if item in self.assets
                ]}
            if method == "snapshot_file":
                assert arguments == {}
                data = json.dumps(self.snapshot, ensure_ascii=False).encode("utf-8")
                path = self.workspace / f"snapshot-{len(self.calls)}.json"
                path.write_bytes(data)
                return {
                    "path": path.name, "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            if method == "apply_metadata_file":
                assert set(arguments) == {"path"}
                assert not Path(arguments["path"]).is_absolute()
                path = (self.workspace / arguments["path"]).resolve(strict=True)
                assert path.is_relative_to(self.workspace.resolve())
                self.snapshot = json.loads(path.read_bytes())
                return {"ok": True}
            if method != "export_file":
                raise AssertionError("unsupported library method: " + method)
            data = self.files[arguments["filename"]]
            path = self.workspace / f"export-{len(self.calls)}.png"
            path.write_bytes(data)
            return {
                "path": path.name, "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        assert (service, method) == ("library.import@1", "import_batch")
        for item in arguments["items"]:
            assert not Path(item["path"]).is_absolute()
            path = (self.workspace / item["path"]).resolve()
            assert path.is_relative_to(self.workspace.resolve())
            data = path.read_bytes()
            self.imports.append(data)
            digest = hashlib.sha256(data).hexdigest()
            self.snapshot["memes"].append({
                "filename": digest[:16] + path.suffix, "sha256": digest,
                "dir": "", "sort_order": len(self.snapshot["memes"]),
            })
            for identity in self.import_result["imported_ids"]:
                if type(identity) is int and identity > 0:
                    self.assets[identity] = {
                        "id": identity, "filename": digest[:16] + path.suffix,
                        "sha256": digest, "size": len(data),
                    }
        return deepcopy(self.import_result)


class MemoryConnection:
    # 完全内存化的短读/短写管道，不创建任何 socket。
    def __init__(self, data=b"", chunk=7):
        self.data = bytearray(data)
        self.sent = []
        self.chunk = chunk
        self.closed = False
        self.timeouts = []

    def receive_bytes(self, size):
        # 逼迫服务正确处理短读。
        size = min(size, self.chunk)
        chunk = bytes(self.data[:size])
        del self.data[:size]
        return chunk

    def send_bytes(self, data):
        # 记录完整 wire bytes，不跨宿主 RPC。
        self.sent.append(data)

    def settimeout(self, timeout):
        # 观察握手/空闲超时选择。
        self.timeouts.append(timeout)

    def close(self):
        # 幂等关闭标志。
        self.closed = True
