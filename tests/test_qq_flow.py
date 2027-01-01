"""QQ 专属来源 → 公共任务 → 文件和图库的完整隔离测试。"""

import json
import time
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from src import webui
from src.database import MemeDB
from src.extraction_job import ExtractionJob


def test_qq_marked_names_and_library(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    db = MemeDB(tmp_path / "db.sqlite")
    cfg = SimpleNamespace(cache_dir=cache, get=lambda key, default=None: default)
    monkeypatch.setattr(webui, "get_config", lambda: cfg)
    monkeypatch.setattr(webui, "get_db", lambda: db)
    monkeypatch.setattr(webui, "build_manifest", lambda: None)
    monkeypatch.setattr(webui, "current_job", ExtractionJob())
    api = webui.SettingsApi(webui.WebUI())
    monkeypatch.setattr(api, "_qq_root", lambda: str(tmp_path))
    monkeypatch.setattr(api, "_invalidate_cache_refresh", lambda: None)
    ori = tmp_path / "12345/nt_qq/nt_data/Emoji/personal_emoji/Ori"
    ori.mkdir(parents=True)
    key = "deadbeef" * 4
    img = ori / (key + ".jpg")
    Image.new("RGB", (20, 20), "orange").save(img, format="GIF")
    out = tmp_path / "output"

    def run(source, data, mark=False):
        opts = {"mode": "both", "output_dir": str(out), "preserve_names": True}
        if mark:
            opts["mark_names"] = True
        r = api.start_extraction(source, dict(data, account="12345"), opts)
        assert r["ok"], r
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            status = api.get_extraction_progress(r["job_id"])
            if status["status"] != "running":
                break
            time.sleep(0.02)
        assert status["status"] == "completed" and not status["failed"], status
        return status

    assert run("qqnt.local", {"include_favorites": True})["imported"] == 1
    assert any(
        "[无名]" not in f.name and "QQ收藏" in f.parent.name for f in out.rglob("*.gif")
    )
    assert (
        run("qqnt.local", {"include_favorites": True, "remarks": {key: "新备注"}})[
            "duplicates"
        ]
        == 1
    )
    item = db.get_all()[0]
    assert item["original_name"] == "新备注"
    db.set_original_name(item["id"], "手动命名")
    assert (
        run("qqnt.local", {"include_favorites": True, "remarks": {key: "不能覆盖"}})[
            "duplicates"
        ]
        == 1
    )
    assert db.get_all()[0]["original_name"] == "手动命名"
    pack = ori.parents[1] / "marketface"
    (pack / "json").mkdir(parents=True)
    (pack / "23456").mkdir()
    manifest = {"id": "23456", "name": "猫猫", "imgs": [{"id": key, "name": "点赞"}]}
    (pack / "json/23456.jtmp").write_text(json.dumps(manifest), encoding="utf-8")
    Image.new("RGB", (24, 24), "blue").save(pack / "23456" / key, format="GIF")
    assert api.scan_qq_market("12345")[0]["count"] == 1
    assert (
        run(
            "qqnt.local",
            {
                "include_favorites": False,
                "ids": ["23456"],
                "allow_network": False,
                "prefer_hd": False,
            },
            mark=True,
        )["imported"]
        == 1
    )
    assert any("[有名]点赞" in f.name for f in Path(out).rglob("*.gif"))
    assert {r["original_name"] for r in db.get_all()} == {"手动命名", "点赞"}
    # 合并来源一次性产出个人收藏套装与商城套装，共享总进度
    fav2 = ori / ("f00dbeef" * 4 + ".png")
    Image.new("RGB", (18, 18), "green").save(fav2, format="PNG")
    combined = run(
        "qqnt.local",
        {
            "include_favorites": True,
            "ids": ["23456"],
            "allow_network": False,
            "prefer_hd": False,
        },
    )
    assert combined["total"] == 3 and combined["imported"] == 1
