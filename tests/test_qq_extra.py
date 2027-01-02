import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from src import qq_extra


def save_png(path, color=(1, 2, 3)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (12, 12), color).save(path, format="PNG")


def ctx(options):
    return SimpleNamespace(
        options=options,
        temp_dir=Path(options["temp_dir"]),
        cancelled=lambda: bool(options.get("_cancelled")),
        set_total=lambda n: options.__setitem__("_total", n),
        warning=lambda m: None,
        error=lambda m: None,
    )


def test_market_subpath_validation():
    assert qq_extra._market_subpath("QQ_Test/pack") == "QQ_Test/pack"
    assert qq_extra._market_subpath(qq_extra._QQ_PUBLIC + "/QQ_Test") == "QQ_Test"
    assert qq_extra._market_subpath("../../DCIM") is None
    assert qq_extra._market_subpath("") is None


def test_mobile_precondition_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(qq_extra.adb_util, "detect_adb", lambda: "")
    with pytest.raises(ValueError, match="ADB"):
        list(qq_extra.iter_mobile(ctx({"temp_dir": str(tmp_path)})))
    with pytest.raises(ValueError, match="子路径"):
        list(
            qq_extra.iter_mobile(
                ctx(
                    {
                        "temp_dir": str(tmp_path),
                        "mobile_favorites": False,
                        "mobile_market": True,
                        "mobile_market_subpath": "..",
                    }
                )
            )
        )


def test_pull_directory_cancellable(tmp_path):
    import subprocess

    calls = []

    class FakeProc:
        def __init__(self, *a, **kw):
            self.killed = False
            calls.append(self)

        def poll(self):
            return None if not self.killed else 1

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            return 0

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess, "Popen", FakeProc)
        c = ctx({"temp_dir": str(tmp_path), "_cancelled": True})
        t0 = time.monotonic()
        with pytest.raises(qq_extra._CancelledPull):
            qq_extra._pull_directory("adb", "s", "/r/fav", tmp_path / "d", c)
        assert time.monotonic() - t0 < 2
        assert calls[0].killed


def test_iter_received_streams_and_excludes_manifest_packs(tmp_path):
    root = tmp_path / "123" / "nt_qq" / "nt_data" / "Emoji"
    save_png(root / "emoji-recv" / "2026-01" / "Ori" / "m1.png")
    save_png(root / "emoji-recv" / "2026-01" / "Thumb" / "t1.png")
    (root / "marketface" / "json").mkdir(parents=True)
    (root / "marketface" / "json" / "888.jtmp").write_text(
        '{"id": "888", "name": "包", "imgs": [{"id": "a"}]}', encoding="utf-8"
    )
    save_png(root / "marketface" / "888" / "a.png")
    save_png(root / "marketface" / "loose" / "x.png")
    opts = {
        "account": "123",
        "userdata_path": str(tmp_path),
        "temp_dir": str(tmp_path),
        "received_originals": True,
        "received_market_plain": True,
    }
    items = list(qq_extra.iter_received(ctx(opts)))
    names = sorted(Path(i["path"]).name for i in items)
    assert names == ["m1.png", "x.png"] and opts["_total"] == 2
