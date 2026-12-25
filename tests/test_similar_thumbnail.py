import base64
import hashlib
import io
import json
import tempfile
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from wsgiref.simple_server import make_server

import pytest
from PIL import Image, ImageDraw

from src import config, manifest, webui
from src.database import MemeDB


class _Config:
    """隔离测试配置，避免触及宿主机真实数据与配置目录"""

    def __init__(self, root):
        self.data_dir = root / "data"
        self.cache_dir = root / "cache"
        self.thumbnail_dir = root / "thumbs"
        for directory in (self.data_dir, self.cache_dir, self.thumbnail_dir):
            directory.mkdir()

    def get(self, key, default=None):
        return default


def test_get_all_phash_includes_file_hash_and_excludes_stego(tmp_path):
    """验证 get_all_phash 返回 file_hash 且继续过滤隐写载体行"""
    db = MemeDB(tmp_path / "phash.db")
    try:
        sha = "a" * 64
        stego_sha = "b" * 64
        mid = db.add_meme(
            filename="visible.png",
            file_hash=sha,
            original_name="visible",
            perceptual_hash=0x123456789ABCDEF0,
        )
        db.add_meme(
            filename="carrier.gif",
            file_hash=stego_sha,
            original_name="carrier",
            stego_of_hash=sha,
            perceptual_hash=0x123456789ABCDEF0,
        )
        rows = db.get_all_phash()
        assert len(rows) == 1
        assert rows[0]["id"] == mid
        assert rows[0]["file_hash"] == sha
    finally:
        db.close()


@pytest.mark.parametrize("cached", [False, True])
def test_similar_upload_candidate_thumbnail(monkeypatch, tmp_path, cached):
    """通过隔离数据库与本地 HTTP 路由验证相似图候选缩略图可正常加载"""
    cfg = _Config(tmp_path)
    db = MemeDB(tmp_path / "test.db")
    monkeypatch.setattr(webui, "get_db", lambda: db)
    monkeypatch.setattr(webui, "get_config", lambda: cfg)
    monkeypatch.setattr(manifest, "get_db", lambda: db)
    monkeypatch.setattr(manifest, "get_config", lambda: cfg)
    monkeypatch.setattr(config, "get_config", lambda: cfg)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    ui = webui.WebUI.__new__(webui.WebUI)
    ui._cfg = cfg
    captured = {}
    monkeypatch.setattr(
        webui.bottle, "run", lambda app, **kw: captured.setdefault("app", app)
    )
    ui._port = 17999
    ui._setup_bottle()
    opener = build_opener(ProxyHandler({}))
    token = None

    img = Image.new("RGB", (96, 96), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((8, 14, 58, 82), fill="#224488")
    draw.ellipse((43, 18, 90, 65), fill="#f0a020")
    draw.line((4, 90, 91, 12), fill="black", width=3)

    def encode(level):
        buf = io.BytesIO()
        img.save(buf, "PNG", compress_level=level)
        return buf.getvalue()

    original, similar = encode(0), encode(9)
    sha = hashlib.sha256(original).hexdigest()
    assert hashlib.sha256(similar).hexdigest() != sha

    with make_server("127.0.0.1", 0, captured["app"]) as server:
        ui._port = server.server_port
        base = f"http://127.0.0.1:{ui._port}"

        def serve():
            try:
                server.serve_forever(poll_interval=0.05)
            finally:
                db.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()

        def upload(name, payload):
            request = Request(
                base + "/api/upload/",
                data=json.dumps(
                    {
                        "files": [
                            {"name": name, "data": base64.b64encode(payload).decode()}
                        ]
                    }
                ).encode(),
                headers={"Content-Type": "application/json"},
            )
            with opener.open(request, timeout=5) as response:
                return json.load(response)

        try:
            first = upload("original.png", original)
            assert first["ok"], first
            thumb_path = cfg.thumbnail_dir / f"{sha}.webp"
            if cached:
                with opener.open(base + f"/api/thumb/{sha}", timeout=5) as resp:
                    assert resp.status == 200
                assert thumb_path.is_file()
            else:
                assert not thumb_path.exists()

            result = upload("similar.png", similar)
            assert result["similar_pending"], result
            token = result["token"]
            (candidate,) = result["candidates"]
            assert candidate["id"] == first["id"]
            assert candidate["name"] == "original"

            # 与 SimilarImportDialog.vue 保持一致的缩略图 URL 拼装方式
            candidate_url = base + f"/api/thumb/{candidate['file_hash']}"
            try:
                with opener.open(candidate_url, timeout=5) as response:
                    status = response.status
                    content_type = response.headers.get_content_type()
                    body = response.read()
            except HTTPError as error:
                status, content_type, body = error.code, "", b""
                error.close()

            assert status == 200, (candidate, status, cached)
            assert candidate["file_hash"] == sha
            assert content_type == "image/webp"
            with Image.open(io.BytesIO(body)) as thumb:
                assert thumb.format == "WEBP"
                thumb.load()
            assert thumb_path.is_file()
            assert len(db.get_all()) == 1
        finally:
            if token:
                pending = webui._pop_pending_similar(token)
                if pending:
                    Path(pending["path"]).unlink(missing_ok=True)
            server.shutdown()
            thread.join(timeout=5)
            db.close()
