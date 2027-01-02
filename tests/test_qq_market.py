import io
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from src import qq_market


def png_bytes(color=(10, 20, 30)):
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, format="PNG")
    return buf.getvalue()


def ctx(options, cancel=False):
    return SimpleNamespace(
        options=options,
        temp_dir=tempfile.mkdtemp(prefix="qqm_test_"),
        cancelled=lambda: cancel,
        set_total=lambda n: None,
        warning=lambda m: None,
        log=lambda m: None,
        error=lambda m: (_ for _ in ()).throw(AssertionError(m)),
    )


def _item_bytes(item):
    return item["data"] if "data" in item else Path(item["path"]).read_bytes()


@pytest.fixture
def market_root(tmp_path, monkeypatch):
    mf = tmp_path / "123" / "nt_qq" / "nt_data" / "Emoji" / "marketface"
    (mf / "json").mkdir(parents=True)
    (mf / "23456").mkdir()
    manifest = {
        "id": "23456",
        "name": "测试套装",
        "author": "作者A",
        "mark": "宣传语",
        "supportSize": [270, 120],
        "imgs": [
            {"id": "rid_1", "name": "心"},
            {"id": "rid_aio", "name": "预览"},
            {"id": "rid_2", "name": "", "keywords": ["宇宙"]},
        ],
    }
    (mf / "json" / "23456.jtmp").write_text(json.dumps(manifest), encoding="utf-8")
    Image.new("RGB", (20, 20), "red").save(mf / "23456" / "rid_1", format="PNG")
    Image.new("RGB", (20, 20), "blue").save(mf / "23456" / "rid_2", format="GIF")
    monkeypatch.setattr(qq_market, "_documents_dir", lambda: tmp_path / "none")
    return mf


def test_pack_id_and_catalog(market_root):
    assert qq_market.extract_pack_id("https://qq.com/s?packageId=023456") == "23456"
    with pytest.raises(ValueError):
        qq_market.extract_pack_id("https://qq.com/s?foo=bar")
    packs = qq_market.scan_packs(str(market_root), "123")
    assert len(packs) == 1 and packs[0]["count"] == 2


def test_iter_market_offline_names_author_and_no_aio(market_root):
    items = list(
        qq_market.iter_market(
            ctx(
                {
                    "ids": ["23456"],
                    "userdata_path": str(market_root),
                    "account": "123",
                    "allow_network": False,
                    "prefer_hd": False,
                    "concurrency": 4,
                }
            )
        )
    )
    assert len(items) == 2
    assert all("path" in it for it in items)
    assert items[0]["name"] == "心" and items[0]["pack_name"] == "测试套装"
    assert items[1]["name"] == "宇宙"
    assert items[0]["metadata"] == {"author": "作者A", "mark": "宣传语"}


def test_iter_market_network_fallback_and_cancel(monkeypatch):
    monkeypatch.setattr(qq_market, "_download", lambda *a, **kw: png_bytes())
    monkeypatch.setattr(
        qq_market,
        "_fetch_manifest",
        lambda pid, cancel=None: {
            "id": pid,
            "name": "在线套装",
            "supportSize": [270],
            "imgs": [{"id": "net_a", "name": "甲"}],
        },
    )
    items = list(qq_market.iter_market(ctx({"ids": ["99999"], "allow_network": True})))
    assert len(items) == 1 and _item_bytes(items[0]) == png_bytes()
    with pytest.raises(ValueError):
        list(qq_market.iter_market(ctx({"ids": ["99999"], "allow_network": False})))


def test_obfuscated_local_cache_decodes_offline(tmp_path):
    mf = tmp_path / "marketface"
    (mf / "json").mkdir(parents=True)
    gif_raw = gif_bytes()
    enc = bytearray(gif_raw)
    for s in range(0, len(gif_raw), 50):
        for i in range(s, min(s + 20, len(gif_raw))):
            enc[i] ^= 0xFF
    rid = "a1b2c3d4" * 4
    (mf / "777").mkdir()
    (mf / "777" / rid).write_bytes(bytes(enc))
    m = {"id": "777", "name": "混淆包", "imgs": [{"id": rid, "name": "动图"}]}
    (mf / "json" / "777.jtmp").write_text(json.dumps(m), encoding="utf-8")
    monkeypatch_ctx = ctx(
        {
            "manifests": [str(mf / "json" / "777.jtmp")],
            "allow_network": False,
            "prefer_hd": False,
        }
    )
    items = list(qq_market.iter_market(monkeypatch_ctx))
    assert len(items) == 1 and _item_bytes(items[0]) == gif_raw


def gif_bytes():
    buf = io.BytesIO()
    Image.new("P", (10, 10), 0).save(buf, format="GIF")
    return buf.getvalue()


def test_iter_market_cancel_and_aio_total(tmp_path, monkeypatch):
    mf = tmp_path / "marketface"
    (mf / "json").mkdir(parents=True)
    m = {"id": "100", "name": "全AIO", "imgs": [{"id": "x_aio"}]}
    (mf / "json" / "100.json").write_text(json.dumps(m), encoding="utf-8")
    monkeypatch.setattr(qq_market, "marketface_dirs", lambda *a: [mf])
    with pytest.raises(ValueError):
        list(qq_market.iter_market(ctx({"ids": ["100"]})))
