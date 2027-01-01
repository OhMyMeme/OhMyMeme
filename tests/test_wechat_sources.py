import hashlib
import io
import json
import sqlite3
from types import SimpleNamespace

import pytest
from PIL import Image

from src import wechat_probe as wp
from src import wechat_sources as ws
from src.extraction import run_extraction


def png_bytes(color=(9, 9, 9)):
    b = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(b, format="PNG")
    return b.getvalue()


def gif_bytes():
    b = io.BytesIO()
    Image.new("RGB", (12, 12), "green").save(b, format="GIF")
    return b.getvalue()


def aes_enc(data, key):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    pad = 16 - len(data) % 16
    data = data + bytes([pad]) * pad
    e = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
    return e.update(data) + e.finalize()


@pytest.fixture
def wx_env(tmp_path, monkeypatch):
    acc = tmp_path / "wxid_demo_ab12"
    dbdir = acc / "db_storage" / "emoticon"
    dbdir.mkdir(parents=True)
    conn = sqlite3.connect(dbdir / "emoticon.db")
    conn.executescript(
        "CREATE TABLE kFavEmoticonOrderTable (md5 TEXT);"
        "CREATE TABLE kCustomEmoticonOrderTable (md5 TEXT);"
        "CREATE TABLE kNonStoreEmoticonTable (md5 TEXT, caption TEXT, aes_key TEXT, "
        "cdn_url TEXT, tp_url TEXT, encrypt_url TEXT, extern_url TEXT, thumb_url TEXT, type INT);"
        "CREATE TABLE kStoreEmoticonPackageTable (package_id_ TEXT, package_name_ TEXT, "
        "remove_time_ INT, sort_order_ INT);"
        "CREATE TABLE kStoreEmoticonFilesTable (package_id_ TEXT, md5_ TEXT, sort_order_ INT, "
        "emoticon_offset_ INT, emoticon_size_ INT);"
        "CREATE TABLE kStoreEmoticonCaptionsTable (package_id_ TEXT, md5_ TEXT, language_ TEXT, caption_ TEXT);"
    )
    key16 = ws.derive_emoticon_key("123456789", "wxid_demo")

    for m in ("a" * 32, "b" * 32, "c" * 32, "d" * 32):
        conn.execute("INSERT INTO kFavEmoticonOrderTable VALUES (?)", (m,))
    for m, cap, urls in (
        ("a" * 32, "", ""),
        ("b" * 32, "", ""),
        ("c" * 32, "", "https://wxapp.tc.qq.com/a"),
    ):
        conn.execute(
            "INSERT INTO kNonStoreEmoticonTable VALUES (?,?,?,?,?,?,?,?,?)",
            (m, cap, "", urls, "", "", "", "", 1),
        )

    # Persist：a 本地 PNG、b 本地 GIF（均加密），c 走网络，d 无源
    pdir = acc / "business" / "emoticon" / "Persist"
    (pdir / "aa").mkdir(parents=True)
    (pdir / "aa" / ("a" * 32)).write_bytes(aes_enc(png_bytes((5, 6, 7)), key16))
    (pdir / "bb").mkdir()
    (pdir / "bb" / ("b" * 32)).write_bytes(aes_enc(gif_bytes(), key16))

    # PersistStore 容器：<ps>/<md5前2位>/<完整md5>
    p1, p2 = png_bytes((1, 2, 3)), gif_bytes()
    container = b"\x00" * 4 + p1 + b"\x00\x00" + p2
    pid = "pack001"
    h = hashlib.md5(pid.encode()).hexdigest()
    cpath = acc / "business" / "emoticon" / "PersistStore" / h[:2] / h
    cpath.parent.mkdir(parents=True)
    cpath.write_bytes(aes_enc(container, key16))

    conn.execute(
        "INSERT INTO kStoreEmoticonPackageTable VALUES (?,?,0,1)", (pid, "测试套装")
    )
    for i, (md5, raw, cap, off) in enumerate(
        [
            (hashlib.md5(p1).hexdigest(), p1, "心", 4),
            (hashlib.md5(p2).hexdigest(), p2, "宇宙", 6 + len(p1)),
        ],
        1,
    ):
        conn.execute(
            "INSERT INTO kStoreEmoticonFilesTable VALUES (?,?,?,?,?)",
            (pid, md5, i, off, len(raw)),
        )
        conn.execute(
            "INSERT INTO kStoreEmoticonCaptionsTable VALUES (?,?,?,?)",
            (pid, md5, "zh_CN", cap),
        )
    conn.commit()
    conn.close()
    monkeypatch.setattr(ws, "_OVERVIEW_CACHE", {})
    monkeypatch.setattr(ws, "_LOCAL_KEY_CACHE", {})
    monkeypatch.setattr(ws, "find_local_emoticon_key", lambda *a, **kw: key16)
    return SimpleNamespace(account=str(acc), key16=key16)


def make_ctx(opts):
    errs, warns = [], []
    state = SimpleNamespace(total=0)
    ctx = SimpleNamespace(
        options=opts,
        set_total=lambda n: setattr(state, "total", n),
        cancelled=lambda: False,
        warning=warns.append,
        error=errs.append,
        log=lambda m: None,
    )
    return ctx, errs, state


def test_store_offline_names_and_extraction(wx_env, tmp_path):
    ctx, errs, _ = make_ctx({"account_path": wx_env.account})
    items = list(ws.iter_wechat_store(ctx))
    assert len(items) == 2 and errs == []
    assert [x["name"] for x in items] == ["心", "宇宙"]

    res = run_extraction(
        lambda c: ws.iter_wechat_store(c),
        {
            "mode": "export",
            "output_dir": str(tmp_path / "out"),
            "mark_names": True,
            "source_options": {"account_path": wx_env.account},
        },
        should_stop=lambda: False,
    )
    assert res["status"] == "completed" and res["exported"] == 2
    names = [p.name for p in (tmp_path / "out").rglob("*.png")]
    assert any("[有名]心" in n for n in names)


def test_store_stream_fallback_when_offsets_bad(wx_env, monkeypatch):
    real = ws.load_wechat_metadata

    def fake(**kw):
        data, acc = real(**kw)
        for it in data["packs"][0]["items"]:
            it["offset"] = 1
        return data, acc

    monkeypatch.setattr(ws, "load_wechat_metadata", fake)
    ctx, errs, _ = make_ctx({"account_path": wx_env.account})
    assert len(list(ws.iter_wechat_store(ctx))) == 2 and errs == []


def test_favorites_incremental_no_prefetch(wx_env, monkeypatch):
    calls = []

    def fake_dl(item, cancel=None):
        calls.append(item["url"])
        return png_bytes((7, 7, 7))

    monkeypatch.setattr(ws.wechat_probe, "download_sticker_item", fake_dl)
    ctx, errs, _ = make_ctx(
        {
            "account_path": wx_env.account,
            "allow_network": True,
            "concurrency": 1,
            "remarks": {"c" * 32: "备注C"},
        }
    )
    gen = ws.iter_wechat_favorites(ctx)
    first = next(gen)
    assert first["source_id"] == "a" * 32 and len(calls) == 0
    second = next(gen)
    assert second["data"] == gif_bytes() and len(calls) == 0
    third = next(gen)
    assert third["name"] == "备注C" and len(calls) == 1 and errs == []
    gen.close()


def test_favorites_default_concurrency_parallel_timing(monkeypatch):
    import time

    fakes = [
        {
            "md5": f"{i:032x}",
            "caption": f"图{i}",
            "type": 1,
            "urls": [f"https://wxapp.tc.qq.com/{i}"],
        }
        for i in range(1, 5)
    ]
    monkeypatch.setattr(
        ws,
        "load_wechat_metadata",
        lambda **kw: (
            {"favorites": fakes, "custom": [], "packs": []},
            {"path": "C:/nonexistent_wx", "id": "wxid_t"},
        ),
    )

    def slow_dl(item, cancel=None):
        time.sleep(0.2)
        return png_bytes()

    monkeypatch.setattr(ws.wechat_probe, "download_sticker_item", slow_dl)
    ctx, errs, _ = make_ctx({"account_path": "C:/nonexistent_wx"})
    t0 = time.monotonic()
    items = list(ws.iter_wechat_favorites(ctx))
    elapsed = time.monotonic() - t0
    assert (
        len(items) == 4 and errs == [] and elapsed < 0.6
    ), f"并发未生效 elapsed={elapsed:.2f}s"


def test_metadata_missing_key_error_code(wx_env, monkeypatch):
    # 明文库删除 key 影响为空；测试加密分支取密钥失败错误码
    account = {
        "id": "wxid_demo",
        "path": wx_env.account,
        "db_path": wx_env.account + "/no.db",
        "status": "encrypted_index",
    }
    monkeypatch.setattr(ws, "_pick_or_raise", lambda *a: account)
    monkeypatch.setattr(wp, "_extract_db_key_hex", lambda p: "")
    with pytest.raises(ws.WeChatSourceError) as exc:
        ws.load_wechat_metadata(account_path=wx_env.account, force=True)
    assert exc.value.code == "key_not_found"


def test_decrypt_database_should_cancel_independent_of_global(tmp_path, monkeypatch):
    f = tmp_path / "emoticon.db"
    f.write_bytes(b"\x22" * 8192)
    monkeypatch.setattr(wp, "_WECHAT_CANCEL", True)
    monkeypatch.setattr(wp, "verify_db_enc_key", lambda k, p: True)
    monkeypatch.setattr(wp, "_decrypt_page", lambda k, d, n, ps: d)
    key = b"k" * 32
    out = wp._decrypt_database(
        str(f), key.hex(), merge_wal=False, should_cancel=lambda: False
    )
    assert out is not None and len(out) == 8192
    assert (
        wp._decrypt_database(
            str(f), key.hex(), merge_wal=False, should_cancel=lambda: True
        )
        is None
    )


def test_url_allowlist_and_fakeip(monkeypatch):
    assert wp._url_allowed("https://vweixinf.tc.qq.com/a")
    assert wp._url_allowed("https://mmbiz.qpic.cn/a")
    assert not wp._url_allowed("https://evil.tc.qq.com/a")
    assert not wp._url_allowed("https://vweixinf.tc.qq.com:8443/a")
    assert not wp._url_allowed("https://user:pw@vweixinf.tc.qq.com/a")

    class Resp:
        def __init__(self, b):
            self.b = b

        def read(self, n):
            return self.b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class FakeOpener:
        def open(self, req, timeout=None):
            assert req.full_url.startswith("http://vweixinf.tc.qq.com/")
            return Resp(png_bytes())

    monkeypatch.setattr(wp.urllib.request, "build_opener", lambda *a: FakeOpener())
    monkeypatch.setattr(wp, "_resolve_safe", lambda h: False)
    monkeypatch.setattr(wp, "_resolve_fakeip", lambda h: False)
    assert wp._download_sticker("http://vweixinf.tc.qq.com/a") is None
    monkeypatch.setattr(wp, "_resolve_fakeip", lambda h: True)
    assert wp._download_sticker("http://vweixinf.tc.qq.com/a") is not None


def _make_valid_wal(page, pn=1, db_size=1, bad_ck=False):
    import struct as _st

    def ck(buf, s0=0, s1=0):
        words = _st.unpack("<" + f"{len(buf) // 4}I", buf)
        for i in range(0, len(words), 2):
            s0 = (s0 + words[i] + s1) & 0xFFFFFFFF
            s1 = (s1 + words[i + 1] + s0) & 0xFFFFFFFF
        return s0, s1

    hdr_wo = (
        b"\x37\x7f\x06\x82"
        + (3007000).to_bytes(4, "big")
        + (4096).to_bytes(4, "big")
        + b"\x00" * 4
        + b"sa11sl22"
    )
    s0, s1 = ck(hdr_wo)
    hdr = hdr_wo + _st.pack(">II", s0, s1)
    fh_wo = _st.pack(">II", pn, db_size) + b"sa11sl22"
    pdata = b"\x00" * page
    s0, s1 = ck(fh_wo[:8] + pdata, s0, s1)
    ck_words = (s0, s1 + 1) if bad_ck else (s0, s1)
    return hdr + fh_wo + _st.pack(">II", *ck_words) + pdata


def test_apply_wal_accepts_hex_key(tmp_path, monkeypatch):
    page = 4096
    wal = tmp_path / "emoticon.db-wal"
    wal.write_bytes(_make_valid_wal(page))
    monkeypatch.setattr(
        wp,
        "_decrypt_page",
        lambda k, d, n, ps: (
            bytes(ps) if isinstance(k, bytes) else (_ for _ in ()).throw(TypeError())
        ),
    )
    assert wp._apply_wal(bytearray(b"\x00" * page), (b"k" * 32).hex(), str(wal)) == 1


def test_apply_wal_stops_on_bad_checksum_and_bounds_page(tmp_path):
    page = 4096
    wal = tmp_path / "emoticon.db-wal"
    # Bad checksum frame -> 0 applied; huge page number -> bounded break, no OOM
    wal.write_bytes(_make_valid_wal(page, bad_ck=True))
    out = bytearray(b"\x00" * page)
    assert wp._apply_wal(out, b"k" * 32, str(wal)) == 0
    assert len(out) == page
    wal.write_bytes(_make_valid_wal(page, pn=0xFFFFFFF0))
    out2 = bytearray(b"\x00" * page)
    assert wp._apply_wal(out2, b"k" * 32, str(wal)) == 0
    assert len(out2) == page
