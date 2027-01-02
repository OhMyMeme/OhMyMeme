"""extraction.run_extraction 契约、导出/入库、取消与边界测试。"""

import hashlib
import io
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from src import extraction
from src.extraction import run_extraction
from src.zip_source import iter_zip

RESULT_KEYS = {
    "status",
    "total",
    "processed",
    "exported",
    "imported",
    "duplicates",
    "failed",
    "rejected",
    "cancelled",
    "output_dir",
    "errors",
    "warnings",
    "warning_count",
    "message",
}


def img_bytes(fmt="PNG", color=(255, 0, 0), size=(6, 6)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def source(items):
    def extract(context):
        for item in items:
            yield item

    return extract


def ok_batch(calls=None, **overrides):
    def batch(paths, names):
        if calls is not None:
            snapshot = []
            for path, name in zip(paths, names):
                p = Path(path)
                snapshot.append(
                    {
                        "path": p,
                        "name": name,
                        "exists": p.is_file(),
                        "data": p.read_bytes() if p.is_file() else None,
                    }
                )
            calls.append(snapshot)
        result = {
            "ids": list(range(1, len(paths) + 1)),
            "skipped_dup": 0,
            "rejected": 0,
            "dup_ids": [],
        }
        result.update(overrides)
        if callable(overrides.get("ids")):
            result["ids"] = overrides["ids"](paths, names)
        return result

    return batch


def folder_opts(tmp_path, name="out", **kw):
    opts = {"mode": "export", "output_dir": str(tmp_path / name)}
    opts.update(kw)
    return opts


def files_in(root):
    return sorted(
        p.relative_to(root).as_posix() for p in Path(root).rglob("*") if p.is_file()
    )


def test_export_folder_preserves_bytes_and_uses_real_format(tmp_path):
    png = img_bytes("PNG", (10, 20, 30))
    webp = img_bytes("WEBP", (40, 50, 60))
    fake = tmp_path / "fake.jpg"
    fake.write_bytes(webp)
    items = [
        {"data": png, "name": "点赞.gif"},
        {"path": str(fake), "name": "相片"},
    ]
    out = tmp_path / "out"
    res = run_extraction(source(items), folder_opts(tmp_path))
    assert res["status"] == "completed"
    assert set(res) == RESULT_KEYS
    assert res["total"] == res["processed"] == res["exported"] == 2
    assert res["failed"] == res["duplicates"] == res["imported"] == 0
    assert res["cancelled"] is False
    assert res["output_dir"] == str(out)
    assert files_in(out) == ["点赞.png", "相片.webp"]
    assert (out / "点赞.png").read_bytes() == png
    assert (out / "相片.webp").read_bytes() == webp
    assert fake.read_bytes() == webp


@pytest.mark.parametrize(
    "fmt,ext",
    [
        ("PNG", ".png"),
        ("JPEG", ".jpg"),
        ("GIF", ".gif"),
        ("WEBP", ".webp"),
        ("BMP", ".bmp"),
    ],
)
def test_supported_formats_roundtrip_original_bytes(tmp_path, fmt, ext):
    data = img_bytes(fmt, (3, 4, 5))
    out = tmp_path / "out"
    res = run_extraction(source([{"data": data, "name": "x"}]), folder_opts(tmp_path))
    assert res["status"] == "completed" and res["exported"] == 1
    saved = out / f"x{ext}"
    assert saved.read_bytes() == data


def test_invalid_items_fail_individually_and_continue(tmp_path):
    png = img_bytes()
    good = tmp_path / "good.png"
    good.write_bytes(png)
    out = tmp_path / "out"
    items = [
        {"data": b"not an image", "name": "text"},
        {"data": b"\x89PNG\r\n\x1a\n" + b"junk" * 10, "name": "fake"},
        {"data": png[: len(png) // 2], "name": "trunc"},
        {"path": str(good), "data": png, "name": "both"},
        {"name": "neither"},
        {"path": str(tmp_path / "missing.png"), "name": "missing"},
        {"path": str(tmp_path), "name": "dir"},
        {"data": "text-not-bytes", "name": "str"},
        {"data": b"", "name": "empty"},
        {"data": png, "name": 123},
        "not-a-dict",
        {"data": img_bytes("PNG", (9, 9, 9)), "name": "ok"},
    ]
    res = run_extraction(source(items), folder_opts(tmp_path))
    assert res["status"] == "completed"
    assert res["total"] == res["processed"] == len(items)
    assert res["exported"] == 1
    assert res["failed"] == len(items) - 1
    assert len(res["errors"]) == len(items) - 1
    assert files_in(out) == ["ok.png"]
    assert (out / "ok.png").read_bytes() == img_bytes("PNG", (9, 9, 9))
    assert all(isinstance(e, str) and e for e in res["errors"])


def test_item_size_limit_guards_memory(monkeypatch, tmp_path):
    png = img_bytes()
    monkeypatch.setattr(extraction, "_MAX_ITEM_BYTES", len(png) + 10)
    out = tmp_path / "out"
    res = run_extraction(
        source([{"data": png + b"x" * 11, "name": "big"}, {"data": png, "name": "ok"}]),
        folder_opts(tmp_path),
    )
    assert res["processed"] == 2 and res["failed"] == 1 and res["exported"] == 1
    assert "大小限制" in res["errors"][0]
    assert files_in(out) == ["ok.png"]


def test_mark_names_examples_and_order_fallback(tmp_path):
    png = img_bytes()
    items = [
        {"data": png, "name": "点赞", "source_id": "80b20869abcdef", "order": 2},
        {
            "data": img_bytes("PNG", (1, 1, 1)),
            "name": "",
            "source_id": "0123456789abcdef0123456789abcdef",
            "order": 5,
        },
        {
            "data": img_bytes("PNG", (2, 2, 2)),
            "name": "自动序号",
            "source_id": "abcdef0123456789",
        },
        {"data": img_bytes("PNG", (3, 3, 3)), "name": "   ", "source_id": ""},
    ]
    out = tmp_path / "out"
    res = run_extraction(source(items), folder_opts(tmp_path, mark_names=True))
    assert res["exported"] == 4
    names = set(files_in(out))
    assert "002_[有名]点赞__80b20869.png" in names
    assert "[无名]0123456789abcdef0123456789abcdef.png" in names
    assert "003_[有名]自动序号__abcdef01.png" in names
    digest = hashlib.sha256(img_bytes("PNG", (3, 3, 3))).hexdigest()
    assert f"[无名]{digest}.png" in names


def test_preserve_names_false_uses_source_id_then_fallback(tmp_path):
    png = img_bytes()
    items = [
        {"data": png, "name": "显示名", "source_id": "sid-1"},
        {"data": img_bytes("PNG", (1, 1, 1)), "name": "", "source_id": ""},
    ]
    out = tmp_path / "out"
    res = run_extraction(source(items), folder_opts(tmp_path, preserve_names=False))
    assert res["exported"] == 2
    assert set(files_in(out)) == {"sid-1.png", "meme_002.png"}


def test_safe_names_collisions_and_existing_files(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "同名.png").write_bytes(b"OLD")
    colors = [(i * 10, 1, 2) for i in range(1, 8)]
    names = ["同名", "同名", "../../evil:na?me", "CON", "A", "a", "trail. . "]
    items = [{"data": img_bytes("PNG", c), "name": n} for c, n in zip(colors, names)]
    res = run_extraction(source(items), folder_opts(tmp_path))
    assert res["status"] == "completed" and res["exported"] == 7
    assert (out / "同名.png").read_bytes() == b"OLD"
    new_names = {p.name for p in out.iterdir() if p.is_file() and p.name != "同名.png"}
    assert "同名_2.png" in new_names and "同名_3.png" in new_names
    assert "_CON.png" in new_names
    assert "A.png" in new_names and "a_2.png" in new_names
    evil = [n for n in new_names if "evil" in n]
    assert len(evil) == 1 and ".." not in Path(evil[0]).parts and "/" not in evil[0]
    assert all(p.parent == out for p in out.iterdir())


def test_group_by_pack_directories(tmp_path):
    items = [
        {
            "data": img_bytes("PNG", (1, 0, 0)),
            "name": "cat",
            "pack_name": "可爱/猫",
            "pack_id": "p1",
        },
        {
            "data": img_bytes("PNG", (2, 0, 0)),
            "name": "dog",
            "pack_name": "别名",
            "pack_id": "p1",
        },
        {
            "data": img_bytes("PNG", (3, 0, 0)),
            "name": "x",
            "pack_name": "同名",
            "pack_id": "p2",
        },
        {
            "data": img_bytes("PNG", (4, 0, 0)),
            "name": "y",
            "pack_name": "同名",
            "pack_id": "p3",
        },
        {"data": img_bytes("PNG", (5, 0, 0)), "name": "root"},
        {"data": img_bytes("PNG", (6, 0, 0)), "name": "z", "pack_id": "pid-only"},
    ]
    out = tmp_path / "out"
    res = run_extraction(source(items), folder_opts(tmp_path))
    assert res["exported"] == 6
    assert set(files_in(out)) == {
        "可爱_猫/cat.png",
        "可爱_猫/dog.png",
        "同名/x.png",
        "同名_2/y.png",
        "root.png",
        "pid-only/z.png",
    }
    out2 = tmp_path / "flat"
    flat = [
        {"data": img_bytes("PNG", (7, 0, 0)), "name": "same", "pack_name": "A"},
        {"data": img_bytes("PNG", (8, 0, 0)), "name": "same", "pack_name": "B"},
    ]
    res2 = run_extraction(
        source(flat), folder_opts(tmp_path, name="flat", group_by_pack=False)
    )
    assert res2["exported"] == 2
    assert set(files_in(out2)) == {"same.png", "same_2.png"}


def test_pack_dir_symlink_outside_output_is_rejected(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = out / "evil"
    try:
        os.symlink(str(outside), str(link), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境无法创建目录符号链接")
    items = [{"data": img_bytes(), "name": "x", "pack_name": "evil", "pack_id": "e"}]
    res = run_extraction(source(items), folder_opts(tmp_path))
    assert res["status"] == "completed"
    assert res["failed"] == 1 and res["exported"] == 0
    assert res["errors"] and "链接" in res["errors"][0]
    assert list(outside.iterdir()) == []
    assert not link.is_symlink() or link.resolve() == outside.resolve()


def test_pack_dir_link_guard_without_os_symlink_privileges(monkeypatch, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    real_is_link = extraction._is_link
    monkeypatch.setattr(
        extraction, "_is_link", lambda p: p.name == "evil" or real_is_link(p)
    )
    items = [{"data": img_bytes(), "name": "x", "pack_name": "evil", "pack_id": "e"}]
    res = run_extraction(source(items), folder_opts(tmp_path))
    assert res["status"] == "completed"
    assert res["failed"] == 1 and res["exported"] == 0
    assert res["errors"] and "链接" in res["errors"][0]
    assert not (out / "evil").exists()


def test_skip_duplicates_default_and_disabled(tmp_path):
    png = img_bytes()
    items = [{"data": png, "name": "same"}, {"data": png, "name": "copy"}]
    out = tmp_path / "out"
    res = run_extraction(source(items), folder_opts(tmp_path))
    assert res["processed"] == 2 and res["exported"] == 1 and res["duplicates"] == 1
    assert files_in(out) == ["same.png"]
    out2 = tmp_path / "out2"
    res2 = run_extraction(
        source(items), folder_opts(tmp_path, name="out2", skip_duplicates=False)
    )
    assert res2["processed"] == 2 and res2["exported"] == 2 and res2["duplicates"] == 0
    assert set(files_in(out2)) == {"same.png", "copy.png"}
    assert (out2 / "same.png").read_bytes() == (out2 / "copy.png").read_bytes() == png


def test_import_only_batches_at_most_32_names_and_live_paths(tmp_path):
    calls = []
    contexts = []
    pngs = [img_bytes("PNG", (i, 0, 0)) for i in range(33)]
    items = [
        {"data": data, "name": (f"n{i}" if i % 2 else ""), "source_id": f"id{i}"}
        for i, data in enumerate(pngs)
    ]

    def extract(ctx):
        contexts.append(ctx)
        for item in items:
            yield item

    res = run_extraction(extract, {"mode": "import"}, import_batch=ok_batch(calls))
    assert res["status"] == "completed"
    assert res["output_dir"] == ""
    assert res["exported"] == 0
    assert res["imported"] == res["processed"] == res["total"] == 33
    assert res["failed"] == res["duplicates"] == res["rejected"] == 0
    assert [len(c) for c in calls] == [32, 1]
    flat = [entry for call in calls for entry in call]
    for i, entry in enumerate(flat):
        assert entry["exists"] is True
        assert entry["data"] == pngs[i]
        assert entry["name"] == (f"n{i}" if i % 2 else "")
        assert entry["path"].suffix == ".png"
    assert not contexts[0].temp_dir.exists()
    assert not (tmp_path / "out").exists()


def test_both_folder_imports_exported_paths_and_keeps_original_bytes(tmp_path):
    calls = []
    png = img_bytes("PNG", (11, 22, 33))
    gif = img_bytes("GIF", (44, 55, 66))
    src_gif = tmp_path / "源.gif"
    src_gif.write_bytes(gif)
    items = [
        {"data": png, "name": "有名字"},
        {"path": str(src_gif), "name": ""},
    ]
    out = tmp_path / "out"
    res = run_extraction(
        source(items), folder_opts(tmp_path, mode="both"), import_batch=ok_batch(calls)
    )
    assert res["status"] == "completed"
    assert res["exported"] == res["imported"] == 2
    assert [len(c) for c in calls] == [2]
    for entry, expected_name in zip(calls[0], ["有名字", ""]):
        assert entry["exists"] is True
        assert entry["name"] == expected_name
        assert Path(entry["path"]).parent == out
    assert calls[0][0]["data"] == png and calls[0][1]["data"] == gif
    assert (out / "有名字.png").read_bytes() == png
    assert (out / "meme_002.gif").read_bytes() == gif


def test_zip_export_structure_no_overwrite_and_metadata(tmp_path):
    out = tmp_path / "zipout"
    out.mkdir()
    (out / "memes.zip").write_bytes(b"OLDZIP")
    png = img_bytes("PNG", (7, 8, 9))
    gif = img_bytes("GIF", (10, 11, 12))
    items = [
        {
            "data": png,
            "name": "图1",
            "pack_name": "包A",
            "pack_id": "pa",
            "keywords": ["k1", "k2"],
            "metadata": {"score": 1.5, "nested": {"ok": True}},
        },
        {"data": gif, "source_id": "id123"},
    ]
    res = run_extraction(
        source(items),
        {
            "mode": "export",
            "output_dir": str(out),
            "output_format": "zip",
            "include_metadata": True,
        },
    )
    assert res["status"] == "completed" and res["exported"] == 2
    assert res["output_dir"] == str(out)
    assert (out / "memes.zip").read_bytes() == b"OLDZIP"
    archive = out / "memes_2.zip"
    assert archive.is_file()
    with zipfile.ZipFile(archive) as zf:
        assert zf.testzip() is None
        infos = {info.filename: info for info in zf.infolist()}
        assert set(infos) == {"包A/图1.png", "id123.gif", "metadata.json"}
        assert all(info.compress_type == zipfile.ZIP_STORED for info in infos.values())
        assert zf.read("包A/图1.png") == png
        assert zf.read("id123.gif") == gif
        raw = zf.read("metadata.json").decode("utf-8")
    assert str(tmp_path) not in raw and str(out) not in raw
    doc = json.loads(raw)
    assert doc["version"] == 1 and doc["count"] == 2
    first, second = doc["items"]
    assert first["filename"] == "图1.png" and first["pack"] == "包A"
    assert first["name"] == "图1" and first["source_id"] == ""
    assert first["keywords"] == ["k1", "k2"]
    assert first["metadata"] == {"score": 1.5, "nested": {"ok": True}}
    assert first["sha256"] == hashlib.sha256(png).hexdigest()
    assert first["size"] == len(png) and first["format"] == "png"
    assert second["filename"] == "id123.gif" and second["pack"] == ""
    assert second["source_id"] == "id123" and second["name"] == ""
    assert "path" not in first and "path" not in second


def test_zip_archive_name_override(tmp_path):
    out = tmp_path / "o"
    res = run_extraction(
        source([{"data": img_bytes(), "name": "a"}]),
        {
            "mode": "export",
            "output_dir": str(out),
            "output_format": "zip",
            "archive_name": "../custom.zip",
        },
    )
    assert res["exported"] == 1
    assert (out / "custom.zip").is_file()
    assert not (tmp_path / "custom.zip").exists()


def test_both_zip_imports_live_temp_with_real_extension(tmp_path):
    calls = []
    contexts = []
    png = img_bytes("PNG", (90, 80, 70))

    def extract(ctx):
        contexts.append(ctx)
        yield {"data": png, "name": "图"}

    out = tmp_path / "out"
    res = run_extraction(
        extract,
        {"mode": "both", "output_dir": str(out), "output_format": "zip"},
        import_batch=ok_batch(calls),
    )
    assert res["status"] == "completed"
    assert res["exported"] == res["imported"] == 1
    entry = calls[0][0]
    assert entry["exists"] is True and entry["data"] == png
    assert entry["path"].suffix == ".png"
    assert entry["path"].is_relative_to(contexts[0].temp_dir)
    assert not contexts[0].temp_dir.exists()
    with zipfile.ZipFile(out / "memes.zip") as zf:
        assert zf.read("图.png") == png


def test_import_result_accounting_counts_missing_as_failed(tmp_path):
    items = [{"data": img_bytes("PNG", (i, 1, 1)), "name": f"n{i}"} for i in range(4)]
    res = run_extraction(
        source(items),
        {"mode": "import"},
        import_batch=ok_batch(ids=["m1"], skipped_dup=1, rejected=1, dup_ids=["old"]),
    )
    assert res["status"] == "completed"
    assert res["processed"] == 4
    assert res["imported"] == 1 and res["duplicates"] == 1 and res["rejected"] == 1
    assert res["failed"] == 1
    assert len(res["errors"]) == 1 and "未返回" in res["errors"][0]


def test_import_batch_exception_fails_whole_batch_and_continues(tmp_path):
    calls = []
    items = [{"data": img_bytes("PNG", (i, 2, 2)), "name": f"n{i}"} for i in range(33)]

    def batch(paths, names):
        calls.append(list(names))
        if len(calls) == 1:
            raise RuntimeError("boom")
        return {"ids": [1], "skipped_dup": 0, "rejected": 0, "dup_ids": []}

    res = run_extraction(source(items), {"mode": "import"}, import_batch=batch)
    assert [len(c) for c in calls] == [32, 1]
    assert res["status"] == "completed"
    assert res["processed"] == 33
    assert res["failed"] == 32 and res["imported"] == 1
    assert res["errors"] and "boom" in res["errors"][0]


def test_import_batch_bad_return_type_counts_failed():
    items = [
        {"data": img_bytes(), "name": "a"},
        {"data": img_bytes("PNG", (1, 9, 9)), "name": "b"},
    ]
    res = run_extraction(
        source(items), {"mode": "import"}, import_batch=lambda p, n: None
    )
    assert res["status"] == "completed"
    assert res["imported"] == 0 and res["failed"] == 2 and res["processed"] == 2
    assert res["errors"]


def test_cancel_before_start_even_for_empty_stream():
    progress = []
    called = []

    def extract(ctx):
        called.append(True)
        return iter(())

    res = run_extraction(
        extract,
        {"mode": "export", "output_dir": "unused"},
        should_stop=lambda: True,
        on_progress=progress.append,
    )
    assert called == []
    assert res["status"] == "cancelled" and res["cancelled"] is True
    assert res["processed"] == res["total"] == res["exported"] == 0
    assert progress and progress[-1]["status"] == "cancelled"
    assert progress[-1]["cancelled"] is True
    assert set(progress[-1]) == RESULT_KEYS


def test_cancel_between_items_flushes_pending_imports(tmp_path):
    calls = []
    flag = {"cancel": False}
    items = [{"data": img_bytes("PNG", (i, 3, 3)), "name": f"i{i}"} for i in range(10)]

    def extract(ctx):
        for item in items:
            yield item

    def progress(snapshot):
        if snapshot["processed"] >= 2:
            flag["cancel"] = True

    res = run_extraction(
        extract,
        folder_opts(tmp_path, mode="both"),
        import_batch=ok_batch(calls),
        should_stop=lambda: flag["cancel"],
        on_progress=progress,
    )
    assert res["status"] == "cancelled" and res["cancelled"] is True
    assert res["processed"] == res["exported"] == res["imported"] == 2
    assert len(files_in(tmp_path / "out")) == 2
    assert [len(c) for c in calls] == [2]


def test_cancel_reported_via_context_then_stopiteration(tmp_path):
    flag = {"cancel": False}
    items = [{"data": img_bytes("PNG", (i, 4, 4)), "name": f"i{i}"} for i in range(10)]

    def extract(ctx):
        for i, item in enumerate(items):
            if ctx.cancelled():
                return
            yield item
            if i == 1:
                flag["cancel"] = True

    res = run_extraction(
        extract, folder_opts(tmp_path), should_stop=lambda: flag["cancel"]
    )
    assert res["status"] == "cancelled" and res["cancelled"] is True
    assert res["processed"] == res["exported"] == 2
    assert len(files_in(tmp_path / "out")) == 2


def test_extractor_exception_sets_error_and_keeps_finished_work(tmp_path):
    calls = []
    items = [{"data": img_bytes("PNG", (i, 5, 5)), "name": f"i{i}"} for i in range(2)]

    def extract(ctx):
        for item in items:
            yield item
        raise RuntimeError("来源坏了")

    res = run_extraction(extract, {"mode": "import"}, import_batch=ok_batch(calls))
    assert res["status"] == "error" and res["cancelled"] is False
    assert res["processed"] == res["imported"] == 2 and res["failed"] == 0
    assert any("来源坏了" in e for e in res["errors"])
    assert [len(c) for c in calls] == [2]


def test_context_contract_progress_and_logs(tmp_path):
    source_opts = {"account": "10001"}
    progress = []
    logs = []
    seen = {}
    png1 = img_bytes("PNG", (1, 2, 3))
    png2 = img_bytes("PNG", (4, 5, 6))

    def extract(ctx):
        seen["ctx"] = ctx
        seen["options"] = ctx.options
        seen["temp_dir"] = ctx.temp_dir
        seen["temp_exists"] = ctx.temp_dir.is_dir()
        seen["cancelled"] = ctx.cancelled()
        ctx.set_total(3)
        ctx.log("开始")
        ctx.warning("注意")
        ctx.error("单项坏了")
        yield {"data": png1, "name": "a", "keywords": ["k"], "metadata": {"m": 1}}
        yield {"data": png2, "name": "b"}

    out = tmp_path / "out"
    res = run_extraction(
        extract,
        {"mode": "export", "output_dir": str(out), "source_options": source_opts},
        on_progress=progress.append,
        on_log=logs.append,
    )
    assert seen["options"] is source_opts and seen["options"] == {"account": "10001"}
    assert isinstance(seen["temp_dir"], Path) and seen["temp_exists"] is True
    assert seen["cancelled"] is False
    assert not seen["temp_dir"].exists()
    assert res["status"] == "completed"
    assert res["exported"] == 2 and res["failed"] == 1 and res["processed"] == 3
    assert res["errors"] == ["单项坏了"]
    assert (
        "开始" in logs
        and any("警告：注意" in m for m in logs)
        and any("错误：单项坏了" in m for m in logs)
    )
    assert progress and all(set(p) == RESULT_KEYS for p in progress)
    assert any(p["total"] == 3 and p["processed"] == 0 for p in progress)
    processed_seq = [p["processed"] for p in progress]
    assert processed_seq == sorted(processed_seq)
    assert progress[-1]["status"] == "completed"
    assert progress[-1]["exported"] == 2 and progress[-1]["failed"] == 1
    assert progress[-1]["errors"] == ["单项坏了"]


def test_callback_exceptions_do_not_break_extraction(tmp_path):
    def bad_progress(snapshot):
        raise RuntimeError("ui gone")

    def bad_log(message):
        raise RuntimeError("log gone")

    res = run_extraction(
        source([{"data": img_bytes(), "name": "ok"}]),
        folder_opts(tmp_path),
        on_progress=bad_progress,
        on_log=bad_log,
    )
    assert res["status"] == "completed" and res["exported"] == 1 and not res["errors"]


def test_include_metadata_folder_without_paths_and_skips_duplicates(tmp_path):
    png = img_bytes("PNG", (5, 6, 7))
    out = tmp_path / "out"
    items = [
        {
            "data": png,
            "name": "a",
            "source_id": "s1",
            "keywords": ["tag"],
            "metadata": {"x": 1},
        },
        {"data": png, "name": "dup"},
        {"data": img_bytes("PNG", (8, 9, 10)), "name": "b", "source_id": "s2"},
    ]
    res = run_extraction(source(items), folder_opts(tmp_path, include_metadata=True))
    assert res["exported"] == 2 and res["duplicates"] == 1
    raw = (out / "metadata.json").read_text(encoding="utf-8")
    assert str(tmp_path) not in raw and str(out) not in raw
    doc = json.loads(raw)
    assert doc["count"] == 2 and len(doc["items"]) == 2
    first, second = doc["items"]
    assert first["filename"] == "a.png" and first["pack"] == ""
    assert first["keywords"] == ["tag"] and first["metadata"] == {"x": 1}
    assert first["source_id"] == "s1" and first["name"] == "a"
    assert first["order"] == 1 and second["order"] == 3
    assert first["sha256"] == hashlib.sha256(png).hexdigest()
    assert "path" not in first and "path" not in second
    out2 = tmp_path / "plain"
    run_extraction(
        source([{"data": png, "name": "a"}]), folder_opts(tmp_path, name="plain")
    )
    assert not (out2 / "metadata.json").exists()


def test_import_mode_ignores_include_metadata(tmp_path):
    res = run_extraction(
        source([{"data": img_bytes(), "name": "a"}]),
        {"mode": "import", "include_metadata": True},
        import_batch=ok_batch(),
    )
    assert res["status"] == "completed" and res["imported"] == 1
    assert res["output_dir"] == ""
    assert not (tmp_path / "out").exists()


def test_skip_duplicates_false_still_reports_db_duplicates():
    png = img_bytes()
    seen = []

    def batch(paths, names):
        seen.append((len(paths), list(names)))
        return {"ids": [1], "skipped_dup": 1, "rejected": 0, "dup_ids": [1]}

    res = run_extraction(
        source([{"data": png, "name": "same"}, {"data": png, "name": "copy"}]),
        {"mode": "import", "skip_duplicates": False},
        import_batch=batch,
    )
    assert seen == [(2, ["same", "copy"])]
    assert res["processed"] == 2 and res["imported"] == 1 and res["duplicates"] == 1
    assert res["failed"] == 0 and res["status"] == "completed"


@pytest.mark.parametrize(
    "options",
    [
        "not-a-dict",
        {"mode": "bogus"},
        {"mode": "export"},
        {"mode": "export", "output_dir": "   "},
        {"mode": "export", "output_dir": "x", "output_format": "tar"},
        {"mode": "import", "source_options": []},
    ],
)
def test_invalid_options_raise_value_error(options):
    with pytest.raises(ValueError):
        run_extraction(source([]), options, import_batch=ok_batch())


def test_import_mode_requires_callable_import_batch():
    for mode in ("import", "both"):
        opts = {"mode": mode}
        if mode == "both":
            opts["output_dir"] = "x"
        with pytest.raises(ValueError):
            run_extraction(source([]), opts)
        with pytest.raises(ValueError):
            run_extraction(source([]), opts, import_batch="nope")


def test_non_callable_extractor_and_should_stop():
    with pytest.raises(TypeError):
        run_extraction(None, {"mode": "import"}, import_batch=ok_batch())
    with pytest.raises(TypeError):
        run_extraction(
            source([]), {"mode": "import"}, import_batch=ok_batch(), should_stop=True
        )


def test_output_dir_is_existing_file_returns_error(tmp_path):
    target = tmp_path / "notdir"
    target.write_text("x", encoding="utf-8")
    res = run_extraction(
        source([{"data": img_bytes(), "name": "a"}]),
        {"mode": "export", "output_dir": str(target)},
    )
    assert res["status"] == "error"
    assert res["processed"] == res["exported"] == 0
    assert res["errors"] and "提取失败" in res["errors"][0]
    assert target.read_text(encoding="utf-8") == "x"


def test_extractor_returning_none_is_error(tmp_path):
    res = run_extraction(lambda ctx: None, folder_opts(tmp_path))
    assert res["status"] == "error" and res["errors"]
    assert res["processed"] == 0


def test_path_items_snapshot_before_source_overwrite(tmp_path):
    red = img_bytes("PNG", (255, 0, 0))
    green = img_bytes("PNG", (0, 200, 0))
    shared = tmp_path / "shared.png"

    def extract(ctx):
        shared.write_bytes(red)
        yield {"path": str(shared), "name": "A"}
        shared.write_bytes(green)
        yield {"path": str(shared), "name": "B"}

    calls = []
    res = run_extraction(extract, {"mode": "import"}, import_batch=ok_batch(calls))
    assert res["status"] == "completed" and res["imported"] == 2 and res["failed"] == 0
    assert calls[0][0]["data"] == red and calls[0][1]["data"] == green

    out = tmp_path / "both_zip"
    both_calls = []
    res_both = run_extraction(
        extract,
        {"mode": "both", "output_dir": str(out), "output_format": "zip"},
        import_batch=ok_batch(both_calls),
    )
    assert res_both["imported"] == res_both["exported"] == 2
    assert both_calls[0][0]["data"] == red and both_calls[0][1]["data"] == green
    zpath = next(out.glob("*.zip"))
    with zipfile.ZipFile(zpath) as zf:
        blobs = sorted(zf.read(n) for n in zf.namelist() if not n.endswith("/"))
    assert sorted([red, green]) == blobs


def test_path_items_survive_generator_finally_cleanup(tmp_path):
    png = img_bytes("PNG", (10, 20, 200))
    transient = tmp_path / "transient.png"

    def extract(ctx):
        transient.write_bytes(png)
        try:
            yield {"path": str(transient), "name": "t"}
        finally:
            transient.unlink(missing_ok=True)

    calls = []
    res = run_extraction(extract, {"mode": "import"}, import_batch=ok_batch(calls))
    assert res["status"] == "completed" and res["imported"] == 1 and res["failed"] == 0
    assert calls[0][0]["data"] == png and not transient.exists()


def test_zip_marked_names_round_trip_only_with_matching_manifest(tmp_path):
    rows = [
        {
            "data": img_bytes(),
            "name": "报告__终稿",
            "pack_name": "包",
            "source_id": "a__b",
        },
        {"data": img_bytes(color=(0, 1, 2)), "name": ""},
    ]
    opts = folder_opts(
        tmp_path, output_format="zip", mark_names=True, include_metadata=True
    )
    assert run_extraction(source(rows), opts)["exported"] == 2
    archive = next((tmp_path / "out").glob("*.zip"))
    ctx = SimpleNamespace(
        options={"archive": archive}, set_total=lambda n: None, cancelled=lambda: False
    )
    assert [item["name"] for item in iter_zip(ctx)] == ["报告__终稿", ""]
    changed = tmp_path / "changed.zip"
    with zipfile.ZipFile(archive) as original, zipfile.ZipFile(changed, "w") as z:
        member = original.namelist()[0]
        z.writestr(member, img_bytes(color=(5, 6, 7)))
        z.writestr("metadata.json", original.read("metadata.json"))
    ctx.options["archive"] = changed
    assert next(iter_zip(ctx))["name"] == Path(member).stem


def test_warnings_keep_recent_messages_and_total(tmp_path):
    def extract(ctx):
        for i in range(150):
            ctx.warning(i)
        return []

    result = run_extraction(extract, folder_opts(tmp_path))
    assert result["warning_count"] == 150
    assert result["warnings"] == [str(i) for i in range(50, 150)]
    assert not result["errors"] and not result["failed"]


def test_export_folder_registers_pack_dirs_and_zip_reserves_metadata(tmp_path):
    def extract(ctx):
        yield {"data": img_bytes("PNG", (1, 2, 3)), "name": "first.png"}
        yield {
            "data": img_bytes("PNG", (4, 5, 6)),
            "name": "inner",
            "pack_name": "pack.png",
        }
        yield {"data": img_bytes("PNG", (7, 8, 9)), "name": "pack.png"}

    out = tmp_path / "folder_collision"
    res = run_extraction(extract, {"mode": "export", "output_dir": str(out)})
    assert res["status"] == "completed" and res["exported"] == 3 and res["failed"] == 0
    assert (out / "pack.png").is_dir() and any((out / "pack.png").iterdir())
    root_files = [p for p in out.iterdir() if p.is_file()]
    assert len(root_files) == 2

    entries = [{"data": img_bytes(), "name": "x", "pack_name": "metadata.json"}]
    run_extraction(
        source(entries), folder_opts(tmp_path, name="meta", include_metadata=True)
    )
    assert (tmp_path / "meta/metadata.json").is_file()
    assert (tmp_path / "meta/metadata.json_2/x.png").is_file()

    res_zip = run_extraction(
        source(entries),
        {
            "mode": "export",
            "output_dir": str(tmp_path),
            "output_format": "zip",
            "include_metadata": True,
            "archive_name": "meta_pack.zip",
        },
    )
    assert res_zip["exported"] == 1
    zpath = next((tmp_path).glob("meta_pack*.zip"))
    with zipfile.ZipFile(zpath) as zf:
        names = zf.namelist()
        assert "metadata.json" in names
        assert all(
            n.startswith("metadata.json_2/") for n in names if n != "metadata.json"
        )
        target = tmp_path / "unzipped"
        zf.extractall(target)
    assert (target / "metadata.json").is_file()
    assert (target / "metadata.json_2" / "x.png").is_file()


def test_marked_names_fit_255_utf8_bytes(tmp_path):
    long_cn = "哈" * 80
    res = run_extraction(
        source([{"data": img_bytes(), "name": long_cn, "source_id": "abcdef123456"}]),
        folder_opts(tmp_path, mark_names=True),
    )
    assert res["exported"] == 1 and res["failed"] == 0
    names = files_in(tmp_path / "out")
    assert len(names) == 1 and len(names[0].encode("utf-8")) <= 255


def test_default_mode_is_import_and_qqnt_total_counts_images(tmp_path):
    from types import SimpleNamespace

    from src import qqnt_extract

    res = run_extraction(
        source([{"data": img_bytes(), "name": "x"}]), {}, import_batch=ok_batch()
    )
    assert (
        res["status"] == "completed"
        and res["imported"] == 1
        and res["output_dir"] == ""
    )

    root = tmp_path / "qq_user"
    folder = root / "10001" / "nt_qq" / "nt_data" / "Emoji" / "personal_emoji" / "Ori"
    folder.mkdir(parents=True)
    (folder / "a.png").write_bytes(img_bytes("PNG", (1, 1, 1)))
    (folder / "b.png").write_bytes(img_bytes("PNG", (2, 2, 2)))
    (folder / "readme.txt").write_text("not image", encoding="utf-8")
    totals, warnings = [], []
    ctx = SimpleNamespace(
        options={"userdata_path": str(root), "account": "10001"},
        set_total=totals.append,
        warning=warnings.append,
        cancelled=lambda: False,
    )
    items = list(qqnt_extract.iter_favorites(ctx))
    assert totals == [2] and len(items) == 2 and len(warnings) == 1


def test_name_byte_budgets_cover_ids_packs_and_archive(tmp_path):
    long_cn = "哈" * 100
    res = run_extraction(
        source([{"data": img_bytes(), "source_id": long_cn}]),
        folder_opts(tmp_path, name="id_only", mark_names=True),
    )
    assert res["exported"] == 1 and res["failed"] == 0
    out_id = tmp_path / "id_only"
    names_id = [p.name for p in out_id.iterdir()]
    assert len(names_id) == 1 and len(names_id[0].encode("utf-8")) <= 255

    emoji_pack = "😀" * 80
    res_pack = run_extraction(
        source([{"data": img_bytes(), "name": "x", "pack_name": emoji_pack}]),
        folder_opts(tmp_path, name="pack_folder"),
    )
    assert res_pack["exported"] == 1 and res_pack["failed"] == 0
    pack_dirs = [p.name for p in (tmp_path / "pack_folder").iterdir() if p.is_dir()]
    assert len(pack_dirs) == 1 and len(pack_dirs[0].encode("utf-8")) <= 255

    res_z = run_extraction(
        source([{"data": img_bytes(), "name": "x", "pack_name": emoji_pack}]),
        {
            "mode": "export",
            "output_dir": str(tmp_path / "pack_zip"),
            "output_format": "zip",
            "archive_name": emoji_pack,
        },
    )
    assert res_z["exported"] == 1 and res_z["failed"] == 0
    zfiles = list((tmp_path / "pack_zip").glob("*.zip"))
    assert len(zfiles) == 1 and len(zfiles[0].name.encode("utf-8")) <= 255
    with zipfile.ZipFile(zfiles[0]) as zf:
        for name in zf.namelist():
            assert all(len(part.encode("utf-8")) <= 255 for part in name.split("/"))


def test_folder_pack_dir_avoids_root_file_casefold_and_reuses_dirs(tmp_path):
    out = tmp_path / "case_fold"
    (out).mkdir(parents=True)
    (out / "Same.png").write_bytes(img_bytes("PNG", (200, 1, 1)))
    res = run_extraction(
        source(
            [
                {
                    "data": img_bytes("PNG", (1, 2, 3)),
                    "name": "child",
                    "pack_name": "same.png",
                }
            ]
        ),
        {"mode": "export", "output_dir": str(out)},
    )
    assert res["status"] == "completed" and res["exported"] == 1 and res["failed"] == 0
    dirs = [p for p in out.iterdir() if p.is_dir()]
    assert len(dirs) == 1 and dirs[0].name.casefold() != "same.png"
    assert (out / "Same.png").is_file()

    reuse_dir = tmp_path / "reuse"
    for _ in range(2):
        r = run_extraction(
            source(
                [
                    {
                        "data": img_bytes(),
                        "name": "a",
                        "pack_name": "pkg_a",
                        "pack_id": "7",
                    }
                ]
            ),
            {"mode": "export", "output_dir": str(reuse_dir)},
        )
        assert r["exported"] == 1
    dirs_reuse = [p for p in reuse_dir.iterdir() if p.is_dir()]
    assert [p.name for p in dirs_reuse] == ["pkg_a"]
