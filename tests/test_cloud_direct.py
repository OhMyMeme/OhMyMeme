"""云端直接使用 - sync 侧测试

覆盖：config 默认开关、cloud_missing 差集与容错、cloud-index 缓存原子读写、
download_single 原子落盘、prefetch_thumbs 预取、push 缩略图差集上传与远端删除联动；
webui 侧：云条目混入主网格分页、过滤与计数、云态刷新、cloud_download 校验/去重/后补。
"""

import hashlib
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_sync import _entry, _FakeBackend, _FakeDb

from src import config as config_module
from src import sync
from src.config import Config
from src.manifest import INDEX_FILENAME
from src.sync import (
    _push_thumbs,
    cloud_missing,
    download_single,
    load_cloud_manifest,
    prefetch_thumbs,
    save_cloud_manifest,
)

SHA_A = "aa" * 32
SHA_B = "bb" * 32
SHA_C = "cc" * 32
SHA_D = "dd" * 32


# ─── config 默认值 ───


def test_cloud_direct_default_true(tmp_path):
    cfg = Config(tmp_path / "config.json")
    assert cfg.get("cloud_direct") is True
    assert cfg.get("cloud_thumb_auto_push") is True
    cfg.update_from_dict({"cloud_direct": False})
    assert cfg.get("cloud_direct") is False
    cfg.update_from_dict({"cloud_thumb_auto_push": False})
    assert cfg.get("cloud_thumb_auto_push") is False


# ─── cloud_missing 差集 ───


def test_cloud_missing_diff_fields():
    manifest = {
        "version": 3,
        "memes": [
            {"filename": "local.png", "name": "local", "sha256": SHA_A},
            {
                "filename": "cloud.png",
                "name": "云端图",
                "sha256": SHA_B,
                "tags": ["表情"],
            },
        ],
        "favorite": ["cloud.png"],
        "collections": [],
    }
    out = cloud_missing(manifest, {"local.png"})
    assert [m["filename"] for m in out] == ["cloud.png"]
    assert out[0]["sha256"] == SHA_B
    assert out[0]["tags"] == ["表情"]
    assert out[0]["favorited"] is True
    assert out[0]["collections"] == []


def test_cloud_missing_nested_collections():
    manifest = {
        "memes": [{"filename": "c.png", "name": "c", "sha256": SHA_A}],
        "collections": [
            {
                "name": "动物",
                "filenames": [],
                "children": [
                    {"name": "猫", "filenames": ["c.png"], "children": []},
                ],
            }
        ],
    }
    out = cloud_missing(manifest, set())
    assert out[0]["collections"] == ["动物/猫"]


def test_cloud_missing_skips_invalid_entries():
    manifest = {
        "memes": [
            "not-a-dict",
            {"filename": "bad.png", "name": "bad"},
            {"filename": "../evil.png", "name": "evil", "sha256": SHA_A},
            {"filename": "good.png", "name": "good", "sha256": "AB" * 32},
            {"filename": "fine.png", "name": "fine", "sha256": SHA_C},
        ]
    }
    out = cloud_missing(manifest, set())
    assert [m["filename"] for m in out] == ["fine.png"]


def test_cloud_missing_tolerates_legacy_manifest():
    manifest = {"memes": [{"filename": "old.png", "sha256": SHA_A}]}
    out = cloud_missing(manifest, set())
    assert out[0]["name"] == "old"
    assert out[0]["tags"] == []
    assert out[0]["favorited"] is False
    assert out[0]["collections"] == []
    assert cloud_missing(None, set()) == []
    assert cloud_missing({"memes": "oops"}, set()) == []


# ─── cloud-index 缓存读写 ───


@pytest.fixture
def cloud_cfg(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config_module, "_get_data_dir", lambda: data_dir)
    cfg = Config(tmp_path / "config.json")
    monkeypatch.setattr(sync, "get_config", lambda: cfg)
    return cfg


def test_cloud_manifest_roundtrip(cloud_cfg):
    manifest = {"version": 3, "memes": [{"filename": "a.png", "sha256": SHA_A}]}
    assert save_cloud_manifest(manifest) is True
    assert load_cloud_manifest() == manifest
    assert not list(cloud_cfg.data_dir.glob(".cloud-index-*"))


def test_cloud_manifest_missing_or_corrupt(cloud_cfg):
    assert load_cloud_manifest() is None
    (cloud_cfg.data_dir / "cloud-index.json").write_text("{broken", encoding="utf-8")
    assert load_cloud_manifest() is None


# ─── download_single ───


@pytest.fixture
def fake_bk(monkeypatch):
    bk = _FakeBackend()
    monkeypatch.setattr(sync, "_get_backend", lambda: bk)
    return bk


def test_download_single_success_atomic(fake_bk, tmp_path):
    fake_bk.remote_files.add("a.webp")
    dest = tmp_path / "thumbs" / "a.webp"
    assert download_single("thumbs/a.webp", dest) is True
    assert dest.read_bytes() == b"fake image content"
    assert not (dest.parent / "a.webp.part").exists()


def test_download_single_not_exists(fake_bk, tmp_path):
    dest = tmp_path / "thumbs" / "missing.webp"
    assert download_single("thumbs/missing.webp", dest) is False
    assert not dest.exists()
    assert fake_bk.download_paths == []


def test_download_single_fail_cleans_part(fake_bk, tmp_path):
    fake_bk.exists_overrides["a.webp"] = True  # 存在判定为真但下载失败
    dest = tmp_path / "thumbs" / "a.webp"
    assert download_single("thumbs/a.webp", dest) is False
    assert not dest.exists()
    assert not (dest.parent / "a.webp.part").exists()


# ─── prefetch_thumbs ───


@pytest.fixture
def sync_env(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    (data_dir / "cache").mkdir(parents=True, exist_ok=True)
    (data_dir / "thumbnails").mkdir(parents=True, exist_ok=True)
    cfg = Config(tmp_path / "config.json")
    cfg.set("sync_type", "ftp")
    cfg.set("sync_threads", 1)
    monkeypatch.setattr(config_module, "_get_data_dir", lambda: data_dir)
    monkeypatch.setattr(sync, "get_config", lambda: cfg)
    import src.manifest as manifest_module

    monkeypatch.setattr(manifest_module, "get_config", lambda: cfg)
    db = _FakeDb()
    monkeypatch.setattr("src.manifest.get_db", lambda: db)
    monkeypatch.setattr("src.sync.get_db", lambda: db)
    bk = _FakeBackend()
    monkeypatch.setattr(sync, "_get_backend", lambda: bk)
    (data_dir / INDEX_FILENAME).write_text(
        json.dumps(
            {
                "version": 3,
                "memes": [_entry("test.png", SHA_A)],
                "collections": [],
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "cache" / "test.png").write_bytes(b"x" * 8)
    return SimpleNamespace(cfg=cfg, db=db, bk=bk, data_dir=data_dir)


def test_prefetch_downloads_and_skips(sync_env):
    thumb_dir = sync_env.data_dir / "thumbnails"
    sync_env.bk.remote_files.add(SHA_B + ".webp")
    (thumb_dir / f"{SHA_C}.webp").write_bytes(b"RIFF0000WEBPcached")
    missing = [
        {"sha256": SHA_B},  # 远端有 → 下载
        {"sha256": SHA_C},  # 本地已有 → 直接就绪
        {"sha256": "not-a-sha"},  # 非法 → 跳过
        {"sha256": SHA_A},  # 远端无 → 不就绪
    ]
    ready = prefetch_thumbs(missing, thumb_dir)
    assert ready == 2
    assert (thumb_dir / f"{SHA_B}.webp").read_bytes() == b"fake image content"
    assert (thumb_dir / f"{SHA_C}.webp").read_bytes() == b"RIFF0000WEBPcached"
    assert not (thumb_dir / f"{SHA_A}.webp").exists()
    assert not list(thumb_dir.glob("*.part"))


def test_prefetch_empty_missing_no_connect(sync_env):
    assert prefetch_thumbs([], sync_env.data_dir / "thumbnails") == 0


def test_prefetch_retries_failed_once(sync_env, monkeypatch):
    """首遍下载失败的缩略图在第二遍重试成功"""
    thumb_dir = sync_env.data_dir / "thumbnails"
    sync_env.bk.remote_files.add(SHA_B + ".webp")
    orig = sync_env.bk.file_exists
    calls = {"n": 0}

    def flaky(path):
        if str(path).endswith(SHA_B + ".webp"):
            calls["n"] += 1
            if calls["n"] == 1:
                return False
        return orig(path)

    monkeypatch.setattr(sync_env.bk, "file_exists", flaky)
    ready = prefetch_thumbs([{"sha256": SHA_B}], thumb_dir)
    assert ready == 1
    assert (thumb_dir / f"{SHA_B}.webp").exists()
    assert calls["n"] >= 2


# ─── push 缩略图差集上传与删除联动 ───


def test_push_thumbs_diff_upload(sync_env):
    sync_env.cfg.set("cloud_direct", True)
    thumb_dir = sync_env.data_dir / "thumbnails"
    (thumb_dir / f"{SHA_A}.webp").write_bytes(b"RIFF0000WEBPnew")
    (thumb_dir / f"{SHA_B}.webp").write_bytes(b"RIFF0000WEBPexist")
    (thumb_dir / "legacy_150.png").write_bytes(b"x")  # 旧命名跳过
    sync_env.bk.remote_files.add(SHA_B + ".webp")  # 远端已有 B

    sync.push()

    thumb_uploads = [p for p in sync_env.bk.upload_paths if "/thumbnails/" in p]
    root = sync._remote_root(sync_env.cfg).rstrip("/")
    assert thumb_uploads == [root + "/thumbnails/" + SHA_A + ".webp"]


def test_push_thumbs_off_when_cloud_direct_disabled(sync_env):
    sync_env.cfg.set("cloud_direct", False)
    thumb_dir = sync_env.data_dir / "thumbnails"
    (thumb_dir / f"{SHA_A}.webp").write_bytes(b"RIFF0000WEBPnew")

    sync.push()

    assert not any("/thumbnails/" in p for p in sync_env.bk.upload_paths)


def test_push_thumbs_upload_failure_does_not_fail_push(sync_env):
    sync_env.cfg.set("cloud_direct", True)
    thumb_dir = sync_env.data_dir / "thumbnails"
    (thumb_dir / f"{SHA_A}.webp").write_bytes(b"RIFF0000WEBPnew")
    sync_env.bk.upload_raises.add(SHA_A + ".webp")

    result = sync.push()

    assert result["errors"] == 0
    assert sync.get_sync_progress()["status"] == "done"


def test_push_deletes_remote_thumb_on_delete_remote(sync_env):
    sync_env.cfg.set("sync_delete_remote", True)
    sync_env.bk.remote_memes = {"ghost.png": _entry("ghost.png", SHA_A)}

    result = sync.push()

    assert result["deleted"] == 1
    assert any(
        p.endswith("/thumbnails/" + SHA_A + ".webp") for p in sync_env.bk.delete_calls
    )


# ─── 启动静默补传（cloud_thumb_auto_push） ───


def test_auto_push_thumbs_diff_upload(sync_env):
    sync_env.cfg.set("cloud_direct", True)
    thumb_dir = sync_env.data_dir / "thumbnails"
    (thumb_dir / f"{SHA_A}.webp").write_bytes(b"RIFF0000WEBPnew")
    (thumb_dir / f"{SHA_B}.webp").write_bytes(b"RIFF0000WEBPexist")
    (thumb_dir / "legacy_150.png").write_bytes(b"x")  # 旧命名跳过
    sync_env.bk.remote_files.add(SHA_B + ".webp")  # 远端已有 B

    n = sync.auto_push_thumbs()

    assert n == 1
    root = sync._remote_root(sync_env.cfg).rstrip("/")
    assert sync_env.bk.upload_paths == [root + "/thumbnails/" + SHA_A + ".webp"]


def test_auto_push_thumbs_gates(sync_env):
    sync_env.cfg.set("cloud_direct", False)
    assert sync.auto_push_thumbs() == 0
    sync_env.cfg.set("cloud_direct", True)
    sync_env.cfg.set("cloud_thumb_auto_push", False)
    assert sync.auto_push_thumbs() == 0
    sync_env.cfg.set("cloud_thumb_auto_push", True)
    sync_env.cfg.set("sync_type", "")
    assert sync.auto_push_thumbs() == 0
    assert sync_env.bk.upload_paths == []  # 门控在建连之前，未发生任何上传


def test_start_thumb_autopush_single_flight():
    import threading

    from src import webui as webui_module

    release = threading.Event()
    assert webui_module._start_thumb_autopush(release.wait) is True
    assert webui_module._start_thumb_autopush(lambda: None) is False  # 运行中去重
    release.set()
    for _ in range(200):
        with webui_module._thumb_autopush_lock:
            if not webui_module._thumb_autopush_running:
                break
        time.sleep(0.01)
    with webui_module._thumb_autopush_lock:
        assert webui_module._thumb_autopush_running is False  # 结束复位可再起


def test_push_thumbs_list_fallback_uses_file_exists(sync_env, monkeypatch):
    """list_files 不可用（NotImplementedError）时逐个 file_exists 降级"""

    class _NoListBackend(_FakeBackend):
        def list_files(self, path):
            raise NotImplementedError

    bk = _NoListBackend()
    monkeypatch.setattr(sync, "_get_backend", lambda: bk)
    thumb_dir = sync_env.data_dir / "thumbnails"
    (thumb_dir / f"{SHA_A}.webp").write_bytes(b"RIFF0000WEBPnew")
    bk.remote_files.add(SHA_A + ".webp")  # 远端已有 → 跳过
    (thumb_dir / f"{SHA_B}.webp").write_bytes(b"RIFF0000WEBPnew")

    uploaded = _push_thumbs(bk, "/root", thumb_dir)

    assert uploaded == 1
    assert bk.upload_paths == ["/root/thumbnails/" + SHA_B + ".webp"]


# ─── webui 侧：混入主网格 / 过滤 / 计数 ───


@pytest.fixture(autouse=True)
def _reset_cloud_state():
    from src import webui as webui_module

    def _reset():
        with webui_module._cloud_lock:
            webui_module._cloud_state.update(
                manifest=None,
                missing=[],
                local=frozenset(),
                loaded=False,
                refreshing=False,
            )
        with webui_module._cloud_inflight_lock:
            webui_module._cloud_inflight.clear()
        with webui_module._local_manifest_lock:
            webui_module._local_manifest_cache["key"] = None
            webui_module._local_manifest_cache["order"] = []
        webui_module._sync_status_reset()

    _reset()
    yield
    _reset()


@pytest.fixture
def js(monkeypatch, tmp_path):
    import src.manifest as manifest_module
    from src import webui as webui_module
    from src.database import MemeDB
    from src.webui import JsApi

    data_dir = tmp_path / "data"
    (data_dir / "cache").mkdir(parents=True, exist_ok=True)
    (data_dir / "thumbnails").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config_module, "_get_data_dir", lambda: data_dir)
    cfg = Config(tmp_path / "config.json")
    cfg.set("sync_type", "ftp")
    cfg.set("cloud_direct", True)
    monkeypatch.setattr(sync, "get_config", lambda: cfg)
    monkeypatch.setattr(webui_module, "get_config", lambda: cfg)
    monkeypatch.setattr(webui_module, "guide_ok", lambda: True)
    db = MemeDB(tmp_path / "memes.db")
    monkeypatch.setattr(webui_module, "get_db", lambda: db)
    monkeypatch.setattr(manifest_module, "get_config", lambda: cfg)
    monkeypatch.setattr(manifest_module, "get_db", lambda: db)
    api = JsApi(SimpleNamespace(schedule_hide=lambda: None))
    return SimpleNamespace(api=api, cfg=cfg, db=db, data_dir=data_dir)


def _set_cloud(js, manifest):
    """直接装载云端清单（与刷新线程写入等价：按本地集合预算差集）"""
    from src import webui as webui_module

    local = frozenset(js.db.get_all_filenames())
    with webui_module._cloud_lock:
        webui_module._cloud_state.update(
            manifest=manifest,
            missing=cloud_missing(manifest, local),
            local=local,
            loaded=True,
        )


def _png_bytes():
    import io

    from PIL import Image as PILImage

    buf = io.BytesIO()
    PILImage.new("RGB", (4, 4), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _names(rows):
    return [r["filename"] for r in rows]


def test_search_memes_cloud_tail_paging(js):
    js.db.add_meme(filename="a.png", file_hash=SHA_A)
    _set_cloud(
        js,
        {
            "memes": [
                {"filename": "c.png", "name": "云端c", "sha256": SHA_C},
                {"filename": "d.png", "name": "云端d", "sha256": SHA_D},
            ]
        },
    )
    api = js.api
    rows = api.search_memes("", None, None, 0, 10)
    assert _names(rows) == ["a.png", "c.png", "d.png"]
    assert rows[1]["cloud"] is True
    assert rows[1]["file_hash"] == SHA_C
    assert "id" not in rows[1]
    assert _names(api.search_memes("", None, None, 1, 10)) == ["c.png", "d.png"]
    assert _names(api.search_memes("", None, None, 2, 10)) == ["d.png"]
    assert api.search_memes("", None, None, 3, 10) == []
    assert _names(api.search_memes("", None, None, 0, 1)) == ["a.png"]
    assert _names(api.search_memes("", None, None, 1, 1)) == ["c.png"]
    assert _names(api.search_memes("", None, None, 2, 1)) == ["d.png"]
    assert api.count_memes() == 3


def test_cloud_order_follows_manifest(js):
    """本地与云行统一按云端 manifest memes 序穿插（远端排序），不做文件名重排；
    不在清单的本地行置顶，分页切片对合并结果生效"""
    js.db.add_meme(filename="a.png", file_hash=SHA_A)
    _set_cloud(
        js,
        {
            "memes": [
                {"filename": "z.png", "name": "z", "sha256": SHA_B},
                {"filename": "m.png", "name": "m", "sha256": SHA_C},
                {"filename": "a.png", "name": "本地已有", "sha256": SHA_A},
                {"filename": "c.png", "name": "c", "sha256": SHA_D},
            ]
        },
    )
    api = js.api
    assert _names(api.search_memes("", None, None, 0, 10)) == [
        "z.png",
        "m.png",
        "a.png",
        "c.png",
    ]
    assert _names(api.search_memes("", None, None, 1, 2)) == ["m.png", "a.png"]
    assert _names(api.search_memes("", None, None, 3, 10)) == ["c.png"]
    assert api.count_memes() == 4


def test_cloud_merge_extras_first_and_collection_order(js):
    """不在清单的本地行排最前；分组视图按清单该分组子树 filenames 序穿插"""
    js.db.add_meme(filename="new.png", file_hash=SHA_A)  # 未入清单 → 置顶
    js.db.add_meme(filename="b.png", file_hash=SHA_B)
    js.db.add_meme(filename="a.png", file_hash=SHA_C)
    top = js.db.create_collection("动物")
    js.db.add_memes_to_collection([r["id"] for r in js.db.search(keyword="b.png")], top)
    js.db.add_memes_to_collection([r["id"] for r in js.db.search(keyword="a.png")], top)
    _set_cloud(
        js,
        {
            "memes": [
                {"filename": "x.png", "name": "x", "sha256": SHA_D},
                {"filename": "b.png", "name": "b", "sha256": SHA_B},
                {"filename": "a.png", "name": "a", "sha256": SHA_C},
            ],
            "collections": [
                {"name": "动物", "filenames": ["b.png", "a.png"], "children": []}
            ],
        },
    )
    api = js.api
    # 全局视图：清单序 x,b,a；new.png 不在清单置顶
    assert _names(api.search_memes("", None, None, 0, 10)) == [
        "new.png",
        "x.png",
        "b.png",
        "a.png",
    ]
    # 分组视图：按清单分组子树 filenames 序（b,a），new.png 不在分组不出现
    assert _names(api.search_memes("", None, top, 0, 10)) == ["b.png", "a.png"]
    assert api.count_memes(collection_id=top) == 2
    assert api.count_memes() == 4


def test_search_memes_recent_excludes_cloud(js):
    js.db.add_meme(filename="a.png", file_hash=SHA_A)
    _set_cloud(
        js,
        {
            "memes": [{"filename": "c.png", "name": "c", "sha256": SHA_C}],
            "favorite": ["c.png"],
        },
    )
    assert js.api.search_memes("", None, -3, 0, 10) == []
    assert js.api.count_memes(collection_id=-3) == 0


# ─── 排序模式（sort_mode） ───


def _write_local_manifest(js, filenames):
    import src.manifest as manifest_module

    manifest_module.index_path().write_text(
        json.dumps({"version": 3, "memes": [{"filename": f} for f in filenames]}),
        encoding="utf-8",
    )


def test_sort_mode_name_asc_desc(js):
    js.db.add_meme(filename="a.png", file_hash=SHA_A, original_name="cat")
    js.db.add_meme(filename="b.png", file_hash=SHA_B, original_name="dog")
    js.db.add_meme(filename="c.png", file_hash=SHA_C, original_name="apple")
    api = js.api
    assert _names(api.search_memes("", None, None, 0, 10, "name_asc")) == [
        "c.png",
        "a.png",
        "b.png",
    ]
    assert _names(api.search_memes("", None, None, 0, 10, "name_desc")) == [
        "b.png",
        "a.png",
        "c.png",
    ]
    assert _names(api.search_memes("", None, None, 1, 2, "name_asc")) == [
        "a.png",
        "b.png",
    ]
    # 无效模式回退默认查询序（全量返回）
    rows = api.search_memes("", None, None, 0, 10, "bogus")
    assert set(_names(rows)) == {"a.png", "b.png", "c.png"}


def test_sort_mode_manifest_local_fallback(js):
    js.db.add_meme(filename="a.png", file_hash=SHA_A)
    js.db.add_meme(filename="b.png", file_hash=SHA_B)
    _write_local_manifest(js, ["b.png", "a.png"])
    api = js.api
    assert _names(api.search_memes("", None, None, 0, 10, "manifest")) == [
        "b.png",
        "a.png",
    ]
    assert _names(api.search_memes("", None, None, 0, 10, "manifest_desc")) == [
        "a.png",
        "b.png",
    ]


def test_sort_mode_manifest_extras(js):
    js.db.add_meme(filename="a.png", file_hash=SHA_A)
    js.db.add_meme(filename="b.png", file_hash=SHA_B)
    js.db.add_meme(filename="new.png", file_hash=SHA_D)
    _write_local_manifest(js, ["b.png", "a.png"])
    api = js.api
    # 不在清单的本地行：正序排最前、反向排最后
    assert _names(api.search_memes("", None, None, 0, 10, "manifest")) == [
        "new.png",
        "b.png",
        "a.png",
    ]
    assert _names(api.search_memes("", None, None, 0, 10, "manifest_desc")) == [
        "a.png",
        "b.png",
        "new.png",
    ]


def test_sort_mode_with_cloud(js):
    js.db.add_meme(filename="a.png", file_hash=SHA_A, original_name="apple")
    _set_cloud(
        js,
        {"memes": [{"filename": "c.png", "name": "cat", "sha256": SHA_C}]},
    )
    api = js.api
    rows = api.search_memes("", None, None, 0, 10, "name_asc")
    assert _names(rows) == ["a.png", "c.png"]
    assert rows[1]["cloud"] is True
    assert "id" not in rows[1]
    # manifest 序：本地 a.png 不在清单排最前；云清单序为 c.png
    assert _names(api.search_memes("", None, None, 0, 10, "manifest")) == [
        "a.png",
        "c.png",
    ]
    assert _names(api.search_memes("", None, None, 0, 10, "manifest_desc")) == [
        "c.png",
        "a.png",
    ]


def test_grid_zoom(js, tmp_path):
    """网格缩放只存本机配置，非法档位不覆盖已保存值"""
    assert js.api.get_init_data()["grid_zoom"] == 0
    for level in (-3, 4, 0):
        assert js.api.save_grid_zoom(level, 0) == {"ok": True}
        assert js.api.get_init_data()["grid_zoom"] == level
        assert Config(tmp_path / "config.json").get("grid_zoom") == level
    for invalid in (-4, 5, True, "1", 1.5, None):
        assert not js.api.save_grid_zoom(invalid, 0)["ok"]
    assert js.cfg.get("grid_zoom") == 0
    js.cfg.set("grid_zoom", True)
    assert js.api.get_init_data()["grid_zoom"] == 0


def test_grid_zoom_save_failure(js, tmp_path, monkeypatch):
    """写盘失败后，其他设置的保存也不会带入失败档位"""
    assert js.api.save_grid_zoom(2, 0)["ok"]

    def fail_replace(*args):
        raise PermissionError("config is read-only")

    with monkeypatch.context() as patch:
        patch.setattr(config_module.os, "replace", fail_replace)
        assert not js.api.save_grid_zoom(3, 0)["ok"]
    assert js.api.get_init_data()["grid_zoom"] == 2
    assert Config(tmp_path / "config.json").get("grid_zoom") == 2
    assert js.api.save_sort_mode("name_asc")["ok"]
    assert Config(tmp_path / "config.json").get("grid_zoom") == 2


def test_save_sort_mode(js):
    assert js.api.save_sort_mode("name_asc") == {"ok": True}
    assert js.api._cfg.get("sort_mode") == "name_asc"
    assert js.api.save_sort_mode("bogus") == {
        "ok": False,
        "error": "invalid sort mode",
    }


def test_cloud_filters(js):
    js.db.add_meme(filename="local.png", file_hash=SHA_A)
    top = js.db.create_collection("动物")
    child = js.db.create_collection("猫", parent_id=top)
    _set_cloud(
        js,
        {
            "memes": [
                {
                    "filename": "fav.png",
                    "name": "云端收藏",
                    "sha256": SHA_B,
                    "tags": ["表情"],
                },
                {"filename": "grp.png", "name": "分组图", "sha256": SHA_C},
            ],
            "favorite": ["fav.png"],
            "collections": [
                {
                    "name": "动物",
                    "filenames": [],
                    "children": [
                        {"name": "猫", "filenames": ["grp.png"], "children": []}
                    ],
                }
            ],
        },
    )
    api = js.api
    # 关键字命中云端名称 / 云端标签（本地无命中时仅云端结果）
    assert _names(api.search_memes("云端", None, None, 0, 10)) == ["fav.png"]
    assert _names(api.search_memes("表情", None, None, 0, 10)) == ["fav.png"]
    # 标签交集（与本地 IN 语义一致：须全含）
    assert _names(api.search_memes("", ["表情"], None, 0, 10)) == ["fav.png"]
    assert api.count_memes(tags=["表情"]) == 1
    # 收藏夹虚拟分组含云端收藏
    assert _names(api.search_memes("", None, -2, 0, 10)) == ["fav.png"]
    assert api.count_memes(collection_id=-2) == 1
    # 未分类 = 本地未归组 + 云端无分组条目
    assert _names(api.search_memes("", None, -4, 0, 10)) == ["local.png", "fav.png"]
    assert api.count_memes(collection_id=-4) == 2
    # 分组：父组按全路径前缀递归命中子组成员
    assert _names(api.search_memes("", None, top, 0, 10)) == ["grp.png"]
    assert _names(api.search_memes("", None, child, 0, 10)) == ["grp.png"]
    assert api.count_memes(collection_id=top) == 1


def test_cloud_direct_disabled_hides_everything(js):
    js.db.add_meme(filename="a.png", file_hash=SHA_A)
    _set_cloud(js, {"memes": [{"filename": "c.png", "name": "c", "sha256": SHA_C}]})
    js.cfg.set("cloud_direct", False)
    rows = js.api.search_memes("", None, None, 0, 10)
    assert [r["filename"] for r in rows] == ["a.png"]
    assert js.api.count_memes() == 1
    assert js.api.get_tags() == []


def test_init_data_and_collection_counts_include_cloud(js):
    js.db.add_meme(filename="local.png", file_hash=SHA_A)
    top = js.db.create_collection("动物")
    _set_cloud(
        js,
        {
            "memes": [
                {
                    "filename": "fav.png",
                    "name": "fav",
                    "sha256": SHA_B,
                    "tags": ["云端tag"],
                },
                {"filename": "grp.png", "name": "grp", "sha256": SHA_C},
            ],
            "favorite": ["fav.png"],
            "collections": [{"name": "动物", "filenames": ["grp.png"], "children": []}],
        },
    )
    init = js.api.get_init_data()
    assert [m["filename"] for m in init["memes"]] == ["local.png", "fav.png", "grp.png"]
    assert init["tags"] == ["云端tag"]
    sys_cols = {c["id"]: c for c in init["collections"] if c["id"] < 0}
    assert sys_cols[-2]["count"] == 1  # 云端收藏计入收藏夹
    assert sys_cols[-3]["count"] == 0
    assert sys_cols[-4]["count"] == 2  # local.png + fav.png 未分类
    top_node = next(c for c in init["collections"] if c["id"] == top)
    assert top_node["count"] == 1  # 云端成员计入分组计数


def test_cloud_view_excludes_when_local_gains_file(js):
    _set_cloud(js, {"memes": [{"filename": "c.png", "name": "c", "sha256": SHA_C}]})
    api = js.api
    assert len(api.search_memes("", None, None, 0, 10)) == 1
    js.db.add_meme(filename="c.png", file_hash=SHA_C)
    rows = api.search_memes("", None, None, 0, 10)
    assert len(rows) == 1
    assert "cloud" not in rows[0]
    assert api.count_memes() == 1


# ─── webui 侧：云态刷新 ───


def test_cloud_refresh_worker_success(js, monkeypatch):
    from src import webui as webui_module

    manifest = {
        "version": 3,
        "memes": [{"filename": "c.png", "name": "c", "sha256": SHA_C}],
    }
    monkeypatch.setattr(sync, "download_index", lambda: manifest)
    prefetched = {}
    monkeypatch.setattr(
        sync,
        "prefetch_thumbs",
        lambda missing, d: prefetched.update(n=len(missing)) or 0,
    )
    notified = []
    monkeypatch.setattr(webui_module, "_notify_cloud_ready", lambda: notified.append(1))

    webui_module._cloud_refresh_worker(None)

    with webui_module._cloud_lock:
        assert webui_module._cloud_state["manifest"] == manifest
        assert webui_module._cloud_state["loaded"] is True
        assert webui_module._cloud_state["refreshing"] is False
    assert (js.data_dir / "cloud-index.json").exists()
    assert prefetched["n"] == 1
    assert notified == [1]


def test_cloud_refresh_worker_fetch_fail_keeps_cache(js, monkeypatch):
    from src import webui as webui_module

    stale = {"memes": [{"filename": "old.png", "sha256": SHA_A}]}
    _set_cloud(js, stale)
    monkeypatch.setattr(sync, "download_index", lambda: None)
    monkeypatch.setattr(
        webui_module,
        "_notify_cloud_ready",
        lambda: pytest.fail("拉取失败不应通知前端"),
    )

    webui_module._cloud_refresh_worker(None)

    with webui_module._cloud_lock:
        assert webui_module._cloud_state["manifest"] == stale
        assert webui_module._cloud_state["refreshing"] is False


def test_start_cloud_refresh_gated(js, monkeypatch):
    from src import webui as webui_module

    js.cfg.set("cloud_direct", False)
    assert webui_module._start_cloud_refresh() is False
    js.cfg.set("cloud_direct", True)
    with webui_module._cloud_lock:
        webui_module._cloud_state["refreshing"] = True
    assert webui_module._start_cloud_refresh() is False  # 刷新中去重，不起新线程


def test_run_auto_sync_cloud_hook(js, monkeypatch):
    from src import webui as webui_module

    js.cfg.set("sync_auto_sync", False)
    js.cfg.set("sync_auto_fetch_index", False)
    calls = []
    monkeypatch.setattr(
        webui_module,
        "_start_cloud_refresh",
        lambda fetched=None: calls.append(fetched) or True,
    )
    autopush = []
    monkeypatch.setattr(
        webui_module,
        "_start_thumb_autopush",
        lambda w: autopush.append(w) or True,
    )

    result = js.api.run_auto_sync()

    assert result["error"] == ""
    assert calls == [None]  # fetch 关闭 → 线程内自拉
    assert autopush == [js.api._auto_push_thumbs]  # 启动挂缩略图补传

    manifest = {"memes": []}
    monkeypatch.setattr(sync, "download_index", lambda: manifest)
    js.cfg.set("sync_auto_fetch_index", True)

    result = js.api.run_auto_sync()

    assert result["fetched"] is True
    assert calls == [None, manifest]  # fetch 结果复用
    assert len(autopush) == 2

    # 关闭自动补传开关则不再挂线程
    js.cfg.set("cloud_thumb_auto_push", False)
    js.api.run_auto_sync()
    assert len(autopush) == 2


def test_cloud_refresh_api_calls_start(js, monkeypatch):
    from src import webui as webui_module

    calls = []
    monkeypatch.setattr(
        webui_module,
        "_start_cloud_refresh",
        lambda fetched=None: calls.append(1) or True,
    )
    assert js.api.cloud_refresh() is True
    assert calls == [1]


def test_serve_thumb_404_enqueues_cloud_fetch(js, monkeypatch):
    """云缺失行缩略图 404 → 入队后台补拉；未知 sha 不入队"""
    from test_thumbnails import _build_app, _request

    from src import webui as webui_module

    ui = webui_module.WebUI.__new__(webui_module.WebUI)
    ui._cfg = js.cfg
    ui._port = 17997
    enqueued = []
    monkeypatch.setattr(
        webui_module, "_enqueue_thumb_fetch", lambda sha: enqueued.append(sha)
    )
    _set_cloud(js, {"memes": [{"filename": "c.png", "name": "c", "sha256": SHA_C}]})
    app = _build_app(monkeypatch, ui)

    status, _ = _request(app, f"/api/thumb/{SHA_C}", port=17997)
    assert status.startswith("404")
    assert enqueued == [SHA_C]

    status, _ = _request(app, f"/api/thumb/{'9' * 64}", port=17997)
    assert status.startswith("404")
    assert enqueued == [SHA_C]  # 不在云端缺失集 → 不入队


# ─── webui 侧：cloud_download ───


def test_cloud_download_success(js, monkeypatch):
    from src import webui as webui_module

    data = _png_bytes()
    sha = hashlib.sha256(data).hexdigest()
    _set_cloud(
        js,
        {
            "memes": [
                {
                    "filename": "c.png",
                    "name": "云端c",
                    "sha256": sha,
                    "tags": ["t1"],
                }
            ],
            "favorite": ["c.png"],
        },
    )
    monkeypatch.setattr(
        sync,
        "download_single",
        lambda remote_path, local_path, bk=None: (
            Path(local_path).write_bytes(data) or True
        ),
    )
    copied = {}
    monkeypatch.setattr(
        js.api, "copy_meme", lambda mid: copied.update(id=mid) or {"ok": True}
    )
    notified = []
    monkeypatch.setattr(webui_module, "_notify_cloud_ready", lambda: notified.append(1))

    result = js.api.cloud_download("c.png")

    assert result["ok"] is True
    assert result["status"] == "copied"
    row = js.db.get_by_hash(sha)
    assert row is not None
    assert row["filename"] == "c.png"
    assert (js.data_dir / "cache" / "c.png").read_bytes() == data
    assert copied["id"] == row["id"]
    assert not list((js.data_dir / "cache").glob("cloud-*"))
    with webui_module._cloud_inflight_lock:
        assert "c.png" not in webui_module._cloud_inflight
    rows = js.api.search_memes("", None, None, 0, 10)
    assert len(rows) == 1
    assert rows[0]["id"] == row["id"]
    assert "cloud" not in rows[0]
    # 等异步后补结束（通知为最后一步），防线程跨测试残留
    for _ in range(200):
        if notified:
            break
        time.sleep(0.01)
    assert notified == [1]
    assert js.db.get_meme_tags(row["id"]) == ["t1"]
    assert js.db.is_favorite(row["id"]) is True


def test_cloud_download_sha_mismatch(js, monkeypatch):
    from src import webui as webui_module

    data = b"corrupted-bytes"
    _set_cloud(js, {"memes": [{"filename": "c.png", "name": "c", "sha256": SHA_A}]})
    monkeypatch.setattr(
        sync,
        "download_single",
        lambda remote_path, local_path, bk=None: (
            Path(local_path).write_bytes(data) or True
        ),
    )
    monkeypatch.setattr(
        webui_module,
        "_notify_cloud_ready",
        lambda: pytest.fail("校验失败不应通知前端"),
    )

    result = js.api.cloud_download("c.png")

    assert result["ok"] is False
    assert result["status"] == "sha_mismatch"
    assert js.db.get_by_hash(SHA_A) is None
    assert not (js.data_dir / "cache" / "c.png").exists()
    assert not list((js.data_dir / "cache").glob("cloud-*"))
    with webui_module._cloud_inflight_lock:
        assert "c.png" not in webui_module._cloud_inflight


def test_cloud_download_dedup_existing(js, monkeypatch):
    from src import webui as webui_module

    data = _png_bytes()
    sha = hashlib.sha256(data).hexdigest()
    js.db.add_meme(filename="local_copy.png", file_hash=sha)
    _set_cloud(js, {"memes": [{"filename": "c.png", "name": "c", "sha256": sha}]})
    monkeypatch.setattr(
        sync,
        "download_single",
        lambda remote_path, local_path, bk=None: (
            Path(local_path).write_bytes(data) or True
        ),
    )
    monkeypatch.setattr(js.api, "copy_meme", lambda mid: {"ok": True})
    notified = []
    monkeypatch.setattr(webui_module, "_notify_cloud_ready", lambda: notified.append(1))

    result = js.api.cloud_download("c.png")

    assert result["ok"] is True
    assert js.db.get_by_hash(sha)["filename"] == "local_copy.png"
    assert js.db.count() == 1
    assert not (js.data_dir / "cache" / "c.png").exists()  # 去重不重复落盘
    # 云条目即时移除（本地集合未变，靠显式移除）
    assert js.api.count_memes() == 1
    rows = js.api.search_memes("", None, None, 0, 10)
    assert "cloud" not in rows[0]
    for _ in range(200):
        if notified:
            break
        time.sleep(0.01)
    assert notified == [1]


def test_cloud_download_inflight_busy(js):
    from src import webui as webui_module

    _set_cloud(js, {"memes": [{"filename": "c.png", "name": "c", "sha256": SHA_C}]})
    with webui_module._cloud_inflight_lock:
        webui_module._cloud_inflight.add("c.png")
    result = js.api.cloud_download("c.png")
    assert result["ok"] is False
    assert result["status"] == "busy"


def test_cloud_download_gates(js):
    _set_cloud(js, {"memes": [{"filename": "c.png", "name": "c", "sha256": SHA_C}]})
    js.cfg.set("cloud_direct", False)
    assert js.api.cloud_download("c.png")["status"] == "disabled"
    js.cfg.set("cloud_direct", True)
    js.cfg.set("sync_type", "")
    assert js.api.cloud_download("c.png")["status"] == "no_sync"
    js.cfg.set("sync_type", "ftp")
    assert js.api.cloud_download("missing.png")["status"] == "not_found"


def test_cloud_backfill_metadata(js, monkeypatch):
    from src import webui as webui_module

    mid = js.db.add_meme(filename="x.png", file_hash=SHA_A)
    entry = {
        "filename": "c.png",
        "name": "c",
        "sha256": SHA_C,
        "tags": ["标签1", "标签2"],
        "favorited": True,
        "collections": ["动物/猫"],
    }
    notified = []
    monkeypatch.setattr(webui_module, "_notify_cloud_ready", lambda: notified.append(1))

    js.api._cloud_backfill(mid, entry)

    assert sorted(js.db.get_meme_tags(mid)) == ["标签1", "标签2"]
    assert js.db.is_favorite(mid) is True
    cols = dict((r[1], r[0]) for r in js.db.get_collections())
    assert "动物" in cols and "猫" in cols
    assert js.db.count(collection_id=[cols["猫"]]) == 1
    assert notified == [1]


# ─── 主窗口顶栏同步状态 ───


def test_sync_status_unconfigured_hidden(js):
    js.cfg.set("sync_type", "")
    assert js.api.get_sync_status() == {"configured": False}


def test_sync_status_diff_counts(js, monkeypatch):
    """本地缺失 = 云端有本机没有；云端缺失 = 本机有云端没有"""
    from src import webui as webui_module

    js.db.add_meme(filename="local.png", file_hash=SHA_A)
    js.db.add_meme(filename="new.png", file_hash=SHA_B)
    manifest = {
        "memes": [
            {"filename": "local.png", "sha256": SHA_A},
            {"filename": "remote.png", "sha256": SHA_C},
        ]
    }
    with webui_module._sync_status_lock:
        webui_module._sync_status_state.update(
            manifest=manifest,
            cache_loaded=True,
            checked=True,
            refreshing=False,
            error="",
        )
    refreshed = []
    monkeypatch.setattr(
        webui_module,
        "_start_sync_status_refresh",
        lambda force=False: refreshed.append(force) or False,
    )

    r = js.api.get_sync_status()

    assert r["configured"] is True
    assert r["manifest_state"] == "ok"
    assert r["local_missing"] == 1
    assert r["cloud_missing"] == 1
    assert r["local_count"] == 2
    assert r["remote_count"] == 2
    assert r["synced"] is False
    assert refreshed == []  # 已检查过，轮询不重复拉清单

    js.api.get_sync_status(True)
    assert refreshed == [True]  # 手动重新检查强制拉取


def test_sync_status_synced_and_missing_manifest(js):
    from src import webui as webui_module

    js.db.add_meme(filename="a.png", file_hash=SHA_A)
    with webui_module._sync_status_lock:
        webui_module._sync_status_state.update(
            manifest={"memes": [{"filename": "a.png", "sha256": SHA_A}]},
            cache_loaded=True,
            checked=True,
            refreshing=False,
            error="",
        )
    r = js.api.get_sync_status()
    assert r["synced"] is True
    assert r["local_missing"] == 0 and r["cloud_missing"] == 0

    with webui_module._sync_status_lock:
        webui_module._sync_status_state.update(
            manifest=None, checked=True, refreshing=False, error=""
        )
    r = js.api.get_sync_status()
    assert r["manifest_state"] == "missing"
    assert r["synced"] is False


def test_sync_status_transfer_progress(js, monkeypatch):
    from src import webui as webui_module

    with webui_module._sync_status_lock:
        webui_module._sync_status_state.update(
            manifest={"memes": []},
            cache_loaded=True,
            checked=True,
            refreshing=False,
            error="",
        )
    monkeypatch.setattr(
        sync,
        "get_sync_progress",
        lambda: {
            "status": "uploading",
            "direction": "upload",
            "files_done": 2,
            "files_total": 7,
            "bytes_done": 2048,
            "bytes_total": 8192,
            "progress": 25,
            "speed": 1024,
            "current_file": "a.png",
        },
    )
    r = js.api.get_sync_status()
    t = r["transfer"]
    assert t["active"] is True
    assert t["status"] == "uploading"
    assert t["files_done"] == 2 and t["files_total"] == 7
    assert t["remaining"] == 5
    assert t["speed"] == 1024
    assert t["current_file"] == "a.png"


def test_sync_status_reset_on_cloud_change(js):
    from src import webui as webui_module

    with webui_module._sync_status_lock:
        webui_module._sync_status_state.update(
            manifest={"memes": []}, cache_loaded=True, checked=True
        )
    webui_module._cloud_reset()
    with webui_module._sync_status_lock:
        assert webui_module._sync_status_state["manifest"] is None
        assert webui_module._sync_status_state["checked"] is False
        assert webui_module._sync_status_state["cache_loaded"] is False


def test_sync_status_invalidate_keeps_manifest(js):
    from src import webui as webui_module

    cached = {"memes": [{"filename": "a.png", "sha256": SHA_A}]}
    with webui_module._sync_status_lock:
        webui_module._sync_status_state.update(
            manifest=cached, cache_loaded=True, checked=True, refreshing=False
        )
    webui_module._sync_status_invalidate()
    with webui_module._sync_status_lock:
        assert webui_module._sync_status_state["manifest"] == cached
        assert webui_module._sync_status_state["checked"] is False
        assert webui_module._sync_status_state["refreshing"] is False


def test_sync_status_refresh_worker(js, monkeypatch):
    from src import webui as webui_module

    manifest = {"memes": [{"filename": "a.png", "sha256": SHA_A}]}
    monkeypatch.setattr(sync, "download_index", lambda: manifest)
    with webui_module._sync_status_lock:
        gen = webui_module._sync_status_gen
        webui_module._sync_status_state.update(refreshing=True, checked=False)
    webui_module._sync_status_worker(gen)
    with webui_module._sync_status_lock:
        assert webui_module._sync_status_state["manifest"] == manifest
        assert webui_module._sync_status_state["checked"] is True
        assert webui_module._sync_status_state["refreshing"] is False
        assert webui_module._sync_status_state["error"] == ""


def test_sync_status_refresh_worker_keeps_cache_on_error(js, monkeypatch):
    from src import webui as webui_module

    stale = {"memes": []}
    monkeypatch.setattr(
        sync, "download_index", lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    with webui_module._sync_status_lock:
        gen = webui_module._sync_status_gen
        webui_module._sync_status_state.update(
            manifest=stale, cache_loaded=True, refreshing=True, checked=False
        )
    webui_module._sync_status_worker(gen)
    with webui_module._sync_status_lock:
        assert webui_module._sync_status_state["manifest"] == stale
        assert webui_module._sync_status_state["checked"] is True
        assert webui_module._sync_status_state["refreshing"] is False
        assert "boom" in webui_module._sync_status_state["error"]


def test_sync_status_worker_discards_stale_generation(js, monkeypatch):
    from src import webui as webui_module

    monkeypatch.setattr(sync, "download_index", lambda: {"memes": []})
    with webui_module._sync_status_lock:
        stale_gen = webui_module._sync_status_gen
        webui_module._sync_status_state.update(
            manifest=None, refreshing=True, checked=False
        )
    webui_module._sync_status_reset()
    webui_module._sync_status_worker(stale_gen)
    with webui_module._sync_status_lock:
        assert webui_module._sync_status_state["manifest"] is None
        assert webui_module._sync_status_state["checked"] is False


def test_locate_meme_returns_page_and_index(js):
    """定位到默认「全部」列表：返回 1 基页码与页内序号，非法 id 返回失败"""
    ids = []
    for name in ("a.png", "b.png", "c.png"):
        js.db.add_meme(
            filename=name, file_hash=hashlib.sha256(name.encode()).hexdigest()
        )
        ids.append(js.db.get_by_filename(name)["id"])

    first = js.api.locate_meme(ids[0], 2)
    assert first["ok"] is True
    assert first["index"] == 0 and first["page"] == 1 and first["index_in_page"] == 0
    assert first["total"] == 3 and first["page_size"] == 2

    third = js.api.locate_meme(ids[2], 2)
    assert third["page"] == 2 and third["index_in_page"] == 0

    assert js.api.locate_meme(0)["ok"] is False
    assert js.api.locate_meme(99999)["ok"] is False


def test_locate_meme_follows_cloud_manifest_order(js):
    """云清单可用时按清单序合并后定位，云条目（无 id）不参与命中"""
    for name in ("a.png", "b.png"):
        js.db.add_meme(
            filename=name, file_hash=hashlib.sha256(name.encode()).hexdigest()
        )
    a_id = js.db.get_by_filename("a.png")["id"]
    b_id = js.db.get_by_filename("b.png")["id"]
    _set_cloud(
        js,
        {
            "memes": [
                {"filename": "b.png", "name": "b", "sha256": "b" * 64},
                {"filename": "a.png", "name": "a", "sha256": "a" * 64},
                {"filename": "c.png", "name": "云端c", "sha256": "c" * 64},
            ]
        },
    )

    assert js.api.locate_meme(b_id)["index"] == 0
    assert js.api.locate_meme(a_id)["index"] == 1
    assert js.api.locate_meme(a_id)["total"] == 3


def _add_local(js, *names):
    """建本地行（文件名 + sha），返回 {filename: id}"""
    out = {}
    for name in names:
        js.db.add_meme(
            filename=name, file_hash=hashlib.sha256(name.encode()).hexdigest()
        )
        out[name] = js.db.get_by_filename(name)["id"]
    return out


def test_sort_mode_name_asc_desc(js):
    """名称排序 A-Z / Z-A 对本地行生效，且排序发生在分页切片之前"""
    _add_local(js, "b.png", "a.png", "c.png")

    asc = [
        r["filename"] for r in js.api.search_memes("", None, None, 0, 10, "name_asc")
    ]
    assert asc == ["a.png", "b.png", "c.png"]

    desc = [
        r["filename"] for r in js.api.search_memes("", None, None, 0, 10, "name_desc")
    ]
    assert desc == ["c.png", "b.png", "a.png"]

    page = [
        r["filename"] for r in js.api.search_memes("", None, None, 1, 1, "name_asc")
    ]
    assert page == ["b.png"]


def test_sort_mode_manifest_falls_back_to_local_index(js):
    """无云清单时 manifest 模式回退本地 meme-index.json 顺序，新增本地行排最前"""
    from src.manifest import index_path

    _add_local(js, "a.png", "b.png", "c.png")
    local_index = {
        "version": 3,
        "memes": [{"filename": "c.png"}, {"filename": "a.png"}],
        "collections": [],
        "favorite": [],
    }
    index_path().write_text(json.dumps(local_index), encoding="utf-8")

    asc = [
        r["filename"] for r in js.api.search_memes("", None, None, 0, 10, "manifest")
    ]
    assert asc == ["b.png", "c.png", "a.png"]

    desc = [
        r["filename"]
        for r in js.api.search_memes("", None, None, 0, 10, "manifest_desc")
    ]
    assert desc == ["a.png", "c.png", "b.png"]


def test_sort_mode_locate_meme_same_order(js):
    """排序模式下 locate_meme 与 search_memes 用同一序计算页码"""
    ids = _add_local(js, "b.png", "a.png")
    js.cfg.set("sort_mode", "name_asc")

    assert js.api.locate_meme(ids["a.png"])["index"] == 0
    assert js.api.locate_meme(ids["b.png"])["index"] == 1


def test_sort_mode_invalid_falls_back_to_default(js):
    """非法 sort_mode 视为未指定，退回默认查询序（不报错）"""
    _add_local(js, "b.png", "a.png")
    rows = js.api.search_memes("", None, None, 0, 10, "bogus")
    assert len(rows) == 2


def test_cloud_rows_match_pinyin_keyword(js):
    """云端行也支持拼音检索：全拼与首字母都能命中中文显示名"""
    _set_cloud(
        js,
        {
            "memes": [
                {"filename": "x.png", "name": "表情包", "sha256": "a" * 64},
            ]
        },
    )

    for keyword in ("biaoqingbao", "bqb"):
        rows = js.api.search_memes(keyword, None, None, 0, 10)
        assert [r["filename"] for r in rows] == ["x.png"]
    assert js.api.count_memes(keyword="bqb") == 1


# ─── 性能回归：2000 张时的逐行文件系统调用 ───


def test_find_meme_file_prefers_direct_path(js, monkeypatch):
    """直连路径命中时不再递归遍历缓存目录（翻页逐行调用，递归代价极高）"""
    name = "direct.webp"
    (js.cfg.cache_dir / name).write_bytes(b"x")
    walked = []
    monkeypatch.setattr(
        "src.webui.os.walk", lambda *a, **k: walked.append(a) or iter(())
    )

    assert js.api._find_meme_file(name) == str(js.cfg.cache_dir / name)
    assert walked == []


def test_find_meme_file_falls_back_to_subdir(js):
    """直连路径不存在时仍能找到子目录里的遗留文件"""
    sub = js.cfg.cache_dir / "sub"
    sub.mkdir()
    (sub / "nested.webp").write_bytes(b"x")

    assert js.api._find_meme_file("nested.webp") == str(sub / "nested.webp")


def test_find_meme_file_rejects_unsafe_names(js):
    """路径穿越/绝对路径的文件名不参与拼接（否则会读写缓存目录外的文件）"""
    outside = js.data_dir / "secret.png"
    outside.write_bytes(b"x")

    for bad in ("../secret.png", "..\\secret.png", str(outside), "/etc/passwd"):
        assert js.api._find_meme_file(bad) == ""
        assert js.api._anim_flag(bad, "", js.cfg.cache_dir) is False


def test_find_meme_file_ignores_directory_with_same_name(js):
    """同名目录不算命中（要继续走递归回退）"""
    (js.cfg.cache_dir / "dir.webp").mkdir()

    assert js.api._find_meme_file("dir.webp") == ""


def test_file_cache_follows_storage_switch(js):
    """切换存储目录后不返回旧目录里仍存在的路径"""
    sub = js.cfg.cache_dir / "sub"
    sub.mkdir()
    (sub / "nested.webp").write_bytes(b"x")
    assert js.api._find_meme_file("nested.webp") == str(sub / "nested.webp")

    new_dir = js.data_dir / "cache2"
    new_dir.mkdir()
    js.cfg.set("cache_dir", str(new_dir))

    assert js.api._find_meme_file("nested.webp") == ""


def _anim_webp(name, js):
    """写一个带 ANIM 块的 WebP 并返回文件名"""
    (js.cfg.cache_dir / name).write_bytes(
        b"RIFF\x24\x00\x00\x00WEBPVP8 ANIM" + b"\x00" * 24
    )
    return name


def _spy_probe(monkeypatch, webui_module):
    """包一层动图探测，记录调用次数"""
    calls = []
    real = webui_module._animated_or_none
    monkeypatch.setattr(
        webui_module, "_animated_or_none", lambda p: calls.append(p) or real(p)
    )
    return calls


def test_anim_flag_cached_by_filename_and_hash(js, monkeypatch):
    """动图判定按「文件名 + 内容哈希」缓存：第二次翻页不再开文件"""
    from src import webui as webui_module

    name = _anim_webp("anim.webp", js)
    webui_module._anim_cache.clear()
    calls = _spy_probe(monkeypatch, webui_module)

    assert js.api._anim_flag(name, "hash-a", js.cfg.cache_dir) is True
    assert js.api._anim_flag(name, "hash-a", js.cfg.cache_dir) is True
    assert len(calls) == 1


def test_anim_flag_reprobes_when_hash_changes(js, monkeypatch):
    """同名文件内容被替换（哈希变化）时重新判定，不沿用旧结果"""
    from src import webui as webui_module

    name = _anim_webp("swap.webp", js)
    webui_module._anim_cache.clear()
    calls = _spy_probe(monkeypatch, webui_module)

    assert js.api._anim_flag(name, "hash-a", js.cfg.cache_dir) is True
    (js.cfg.cache_dir / name).write_bytes(b"RIFF\x24\x00\x00\x00WEBPVP8 ")
    assert js.api._anim_flag(name, "hash-b", js.cfg.cache_dir) is False
    assert len(calls) == 2


def test_anim_flag_static_webp_cached_as_false(js, monkeypatch):
    """静态 WebP 的 False 也要缓存（否则每页仍会重开每个文件）"""
    from src import webui as webui_module

    (js.cfg.cache_dir / "still.webp").write_bytes(b"RIFF\x24\x00\x00\x00WEBPVP8 ")
    webui_module._anim_cache.clear()
    calls = _spy_probe(monkeypatch, webui_module)

    assert js.api._anim_flag("still.webp", "h", js.cfg.cache_dir) is False
    assert js.api._anim_flag("still.webp", "h", js.cfg.cache_dir) is False
    assert len(calls) == 1


def test_anim_flag_missing_file_not_cached(js):
    """文件缺失时不写缓存：同步补传/存储迁移补齐后仍能重新判定为动图"""
    from src import webui as webui_module

    webui_module._anim_cache.clear()
    assert js.api._anim_flag("later.webp", "h", js.cfg.cache_dir) is False
    _anim_webp("later.webp", js)
    assert js.api._anim_flag("later.webp", "h", js.cfg.cache_dir) is True


def test_anim_flag_read_failure_not_cached(js, monkeypatch):
    """读取失败（瞬时占用/IO 错误）不写 False 缓存，恢复后仍能判定为动图"""
    from src import webui as webui_module

    name = _anim_webp("locked.webp", js)
    webui_module._anim_cache.clear()
    real = webui_module._animated_or_none
    monkeypatch.setattr(webui_module, "_animated_or_none", lambda p: None)

    assert js.api._anim_flag(name, "h", js.cfg.cache_dir) is False
    assert webui_module._anim_cache == {}

    monkeypatch.setattr(webui_module, "_animated_or_none", real)
    assert js.api._anim_flag(name, "h", js.cfg.cache_dir) is True


def test_legacy_thumb_index_groups_by_id(js):
    """旧版 {id}_* 缩略图按 id 归组，且不误伤 {sha256}.webp"""
    thumb_dir = js.cfg.thumbnail_dir
    (thumb_dir / "7_thumb.png").write_bytes(b"t")
    (thumb_dir / "7_hover.png").write_bytes(b"t")
    (thumb_dir / "21_thumb.png").write_bytes(b"t")
    (thumb_dir / ("a" * 64 + ".webp")).write_bytes(b"t")

    index = js.api._legacy_thumb_index(thumb_dir)
    assert sorted(index) == [7, 21]
    assert len(index[7]) == 2


def test_delete_memes_removes_legacy_thumbs(js):
    """批量删除仍清掉每个 id 的旧版缩略图"""
    ids = _add_local(js, "a.png", "b.png")
    thumb_dir = js.cfg.thumbnail_dir
    legacy = {}
    for name, mid in ids.items():
        (js.cfg.cache_dir / name).write_bytes(b"x")
        legacy[mid] = thumb_dir / f"{mid}_thumb.png"
        legacy[mid].write_bytes(b"t")

    assert js.api.delete_memes(list(ids.values()))["deleted"] == 2
    assert not any(p.exists() for p in legacy.values())


def test_batch_delete_does_not_glob_per_meme(js, monkeypatch):
    """批量删除只扫一次缩略图目录（旧实现每个 id 一次 glob）"""
    from pathlib import Path

    ids = _add_local(js, "a.png", "b.png", "c.png")
    globs = []
    monkeypatch.setattr(Path, "glob", lambda self, pat: globs.append(pat) or iter(()))

    assert js.api.delete_memes(list(ids.values()))["deleted"] == 3
    assert globs == []


def test_manifest_build_reads_mtime_from_single_scan(js, monkeypatch):
    """清单 mtime 取自一次性目录扫描；文件缺失的条目留空；不逐行 stat/exists"""
    import src.manifest as manifest_module
    from src.manifest import INDEX_FILENAME

    ids = _add_local(js, "has.png", "gone.png")
    path = js.cfg.cache_dir / "has.png"
    path.write_bytes(b"x")
    expected = str(int(path.stat().st_mtime))

    exists_calls = []
    stat_calls = []
    real_exists, real_stat = Path.exists, Path.stat

    def counting_exists(path_self):
        exists_calls.append(path_self.name)
        return real_exists(path_self)

    def counting_stat(path_self, **kwargs):
        stat_calls.append(path_self.name)
        return real_stat(path_self, **kwargs)

    monkeypatch.setattr(Path, "exists", counting_exists)
    monkeypatch.setattr(Path, "stat", counting_stat)
    manifest_module.build()

    # 逐行 exists()/stat() 会让这里出现过表情文件名（目录自身的建立检查不算）
    assert {"has.png", "gone.png"}.isdisjoint(exists_calls)
    assert {"has.png", "gone.png"}.isdisjoint(stat_calls)

    written = json.loads((js.cfg.data_dir / INDEX_FILENAME).read_text(encoding="utf-8"))
    by_name = {m["filename"]: m for m in written["memes"]}
    assert by_name["has.png"]["mtime"] == expected
    assert by_name["gone.png"]["mtime"] == ""
    assert len(ids) == 2
