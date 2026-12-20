import hashlib
import json
import sqlite3
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from ohmymeme.application.plugin.points import project_points
from ohmymeme.composition.container import Container


@pytest.fixture
def library(tmp_path, monkeypatch):
    # 使用隔离图库、真实回调与写门，只替换授权、通知和操作租约。
    app = Container(tmp_path / "data")
    host = app.extensions
    action = {
        "execution": "task",
        "uses": ["library@1"],
        "task": {"resources": ["library.transaction"]},
    }
    descriptor = {"actions": [action], "permissions": {"library": ["read", "write"]}}
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    scope = SimpleNamespace(
        plugin_id="example.metadata",
        revision="one",
        descriptor=descriptor,
        workspace=workspace,
        operation=SimpleNamespace(
            lease=lambda resource: nullcontext(), cancel_requested=False
        ),
        action=action,
        cancel_requested=lambda: False,
        active=True,
        accepting_callbacks=True,
        generation=0,
        callbacks=0,
    )
    monkeypatch.setattr(host.callbacks, "_task_scope", lambda _: scope)
    monkeypatch.setattr(host.permissions, "require", Mock())
    monkeypatch.setattr(
        host.permissions, "grants", Mock(return_value={"library.read", "library.write"})
    )
    host.on_library_changed = Mock()
    app.build_manifest = Mock()

    def call(method, **arguments):
        return host.callbacks.call(
            scope.plugin_id,
            "callback.call",
            {
                "task_id": "task",
                "service": "library@1",
                "method": method,
                "arguments": arguments,
            },
        )

    try:
        yield app, scope, call
    finally:
        app.close()


def test_metadata_query(library):
    app, _, call = library
    db = app.db
    a = db.add_meme("a.png", "a", tags=["red"])
    b = db.add_meme("b.gif", "b")
    hidden = db.add_meme("c.gif", "c", stego_of_hash="a")
    db.save_meme_info(a, "a", "A", "first", ["red"])
    parent = db.create_collection("parent")
    child = db.create_collection("child", parent)
    db.add_memes_to_collection([a], child)
    page = call("query", limit=1)
    assert page["has_more"] and page["next_after_id"] == a
    first = page["items"][0]
    assert set(first) == {
        "id",
        "filename",
        "file_hash",
        "name",
        "description",
        "tags",
        "collection_ids",
        "width",
        "height",
        "file_size",
        "mime_type",
        "is_animated",
        "updated_at",
    }
    assert first["collection_ids"] == [child] and first["tags"] == ["red"]
    assert first["description"] == "first" and first["name"] == "A"
    end = call("query", after_id=a, limit=1)
    assert not end["has_more"] and end["next_after_id"] is None
    assert end["items"][0]["id"] == b and end["items"][0]["is_animated"]
    assert call("query", ids=[b, a, a, hidden], limit=1, after_id=b) == {
        "items": [first, *end["items"]],
        "has_more": False,
        "next_after_id": None,
    }
    assert call("query", ids=[])["items"] == []
    assert call("query", collection_id=parent)["items"] == [first]
    for filters in (
        {"missing_description": True},
        {"untagged": True},
        {"exclude_collection_ids": [parent]},
    ):
        assert call("query", **filters) == end
    app.build_manifest.assert_not_called()


def test_previews(library):
    app, scope, call = library
    key = app.db.add_meme("still.png", "still")
    source = app.assets.cache_dir / "still.png"
    Image.new("RGBA", (512, 256)).save(source)
    for fmt in ("jpeg", "png", "webp"):
        result = call("export_preview", meme_id=key, max_edge=128, format=fmt)
        path = scope.workspace / result["path"]
        assert path.parent == scope.workspace and path.name == result["path"]
        assert result["size"] == path.stat().st_size
        assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert result["mime_type"] == "image/" + fmt
        assert not result["grid"] and result["frame_count"] == 1
        with Image.open(path) as image:
            assert image.size == (128, 64) and image.format == fmt.upper()
            if fmt == "jpeg":
                assert image.getpixel((0, 0)) == (255, 255, 255)
    animated = app.db.add_meme("animated.gif", "animated")
    frames = [Image.new("RGB", (80, 80), (x * 40, 0, 0)) for x in range(6)]
    frames[0].save(
        app.assets.cache_dir / "animated.gif", save_all=True, append_images=frames[1:]
    )
    result = call("export_preview", meme_id=animated, max_edge=128, format="png")
    assert result["grid"] and result["frame_count"] == 6
    with Image.open(scope.workspace / result["path"]) as image:
        assert image.size == (128, 128)
        assert [image.getpixel((x, y))[0] for y in (32, 96) for x in (32, 96)] == [
            0,
            80,
            160,
            200,
        ]
    result = call("export_preview", meme_id=animated, animated_grid=False)
    assert not result["grid"] and result["frame_count"] == 6 and result["width"] == 80
    before = set(scope.workspace.iterdir())
    hidden = app.db.add_meme("hidden.png", "hidden", stego_of_hash="still")
    (app.assets.cache_dir / "hidden.png").write_bytes(source.read_bytes())
    with pytest.raises(ValueError, match="asset_missing"):
        call("export_preview", meme_id=hidden)
    with source.open("wb") as handle:
        handle.truncate(64 * 1024 * 1024 + 1)
    with pytest.raises(ValueError, match="asset_too_large"):
        call("export_preview", meme_id=key)
    source.unlink()
    for missing in (key, 999):
        with pytest.raises(ValueError, match="asset_missing"):
            call("export_preview", meme_id=missing)
    assert set(scope.workspace.iterdir()) == before


def test_preview_respects_exif_orientation(library):
    app, scope, call = library
    key = app.db.add_meme("rotate.jpg", "rotate")
    source = app.assets.cache_dir / "rotate.jpg"
    image = Image.new("RGB", (128, 64), "red")
    image.paste("blue", (64, 0, 128, 64))
    exif = Image.Exif()
    exif[274] = 6
    image.save(source, exif=exif)
    result = call("export_preview", meme_id=key, format="png")
    assert (result["width"], result["height"]) == (64, 128)
    with Image.open(scope.workspace / result["path"]) as output:
        assert output.getpixel((32, 16))[0] > 240
        assert output.getpixel((32, 112))[2] > 240
        assert 274 not in output.getexif()


def test_patch_metadata(library):
    app, scope, call = library
    db = app.db
    key = db.add_meme("a.png", "a", tags=["Red", "old"])
    base = {"meme_id": key, "expected_file_hash": "a"}
    changed = app.extensions.on_library_changed

    def patch(**values):
        return call("patch_metadata", items=[{**base, **values}])["results"][0]

    assert patch(meme_id=999)["status"] == "missing"
    assert patch(expected_file_hash="b")["status"] == "conflict"
    changed.assert_not_called()
    assert (
        patch(
            description=" first ", add_tags=["red", "New", "NEW"], remove_tags=["OLD"]
        )["status"]
        == "updated"
    )
    changed.assert_called_once_with()
    assert patch(description="other")["status"] == "unchanged"
    changed.assert_called_once_with()
    assert set(db.get_meme_tags(key)) == {"Red", "New"}
    assert db._get_conn().execute("SELECT count(*) FROM tags").fetchone()[0] == 2
    assert patch(description="second", description_mode="append")["status"] == "updated"
    assert (
        patch(description="second", description_mode="append")["status"] == "unchanged"
    )
    assert (
        patch(description="x" * 4000, description_mode="append", name="skip")["reason"]
        == "description_too_long"
    )
    assert (
        patch(add_tags=[str(i) for i in range(64)], name="skip")["reason"]
        == "too_many_tags"
    )
    assert db.get_meme_info(key)["description"] == "first\nsecond"
    assert patch(description="", description_mode="replace")["status"] == "updated"
    assert db.get_meme_info(key)["description"] == ""
    app.build_manifest.assert_not_called()
    assert patch(name="new")["status"] == "updated"
    assert patch(name="other")["status"] == "unchanged"
    app.build_manifest.assert_called_once_with(prune_empty=False)
    assert patch(name="other", name_mode="replace")["status"] == "updated"
    assert db.get_meme_info(key)["name"] == "other"
    scope.action["task"]["resources"] = []
    with pytest.raises(ValueError, match="resource_declaration_required"):
        patch(name="denied")


def test_patch_metadata_keeps_tags_scoped_to_each_meme(library):
    app, _, call = library
    first = app.db.add_meme("first.png", "f" * 64)
    second = app.db.add_meme("second.png", "s" * 64)
    result = call(
        "patch_metadata",
        items=[
            {"meme_id": first, "expected_file_hash": "f" * 64, "add_tags": ["猫"]},
            {"meme_id": second, "expected_file_hash": "s" * 64, "add_tags": ["狗"]},
        ],
    )
    assert [item["status"] for item in result["results"]] == ["updated", "updated"]
    assert app.db.get_meme_tags(first) == ["猫"]
    assert app.db.get_meme_tags(second) == ["狗"]


def test_patch_validates_all_names_before_write(library):
    app, _, call = library
    key = app.db.add_meme("a.png", "a")
    base = {"meme_id": key, "expected_file_hash": "a"}
    original = app.db.get_meme_info(key)
    for char in ("\n", "\r", "\t", "\x1f", "\x7f", "\ud800"):
        with pytest.raises(ValueError, match="invalid_service_arguments"):
            call(
                "patch_metadata",
                items=[
                    {**base, "description": "first"},
                    {**base, "name": "bad" + char},
                ],
            )
    assert app.db.get_meme_info(key) == original
    app.build_manifest.assert_not_called()
    app.extensions.on_library_changed.assert_not_called()


def test_patch_rename_and_mixed_outcomes_preserve_empty_group(library):
    app, _, call = library
    db = app.db
    empty = db.create_collection("keep")
    key = db.add_meme("a.png", "a" * 64)
    base = {"meme_id": key, "expected_file_hash": "a" * 64}
    app.build_manifest.side_effect = Container.build_manifest.__get__(app)
    rows = call(
        "patch_metadata",
        items=[
            {**base, "name": "renamed", "description": "first"},
            {**base, "name": "unchanged"},
            {**base, "expected_file_hash": "other"},
            {**base, "meme_id": 999},
            {
                **base,
                "description_mode": "append",
                "description": "x" * 4000,
                "add_tags": ["skip"],
            },
        ],
    )["results"]
    assert [row["status"] for row in rows] == [
        "updated",
        "unchanged",
        "conflict",
        "missing",
        "rejected",
    ]
    assert db.get_meme_info(key)["tags"] == []
    assert db.get_collections()[0][0] == empty
    assert (
        json.loads(app.assets.manifest_path.read_bytes())["memes"][0]["name"]
        == "renamed"
    )
    app.build_manifest.assert_called_once_with(prune_empty=False)
    app.extensions.on_library_changed.assert_called_once_with()


def test_patch_rolls_back_on_manifest_error(library):
    app, _, call = library
    key = app.db.add_meme("a.png", "a")
    original = app.db.get_meme_info(key)
    app.build_manifest.side_effect = OSError("publish failed")
    with pytest.raises(OSError, match="publish failed"):
        call(
            "patch_metadata",
            items=[
                {
                    "meme_id": key,
                    "expected_file_hash": "a",
                    "name": "new",
                    "description": "skip",
                    "add_tags": ["skip"],
                }
            ],
        )
    assert app.db.get_meme_info(key) == original
    app.extensions.on_library_changed.assert_not_called()


def test_patch_restores_manifest_on_commit_error(library):
    app, _, call = library
    key = app.db.add_meme("a.png", "a" * 64, original_name="original")
    app.build_manifest.side_effect = Container.build_manifest.__get__(app)
    conn = app.db._get_conn()

    # 仅阻断最终提交，允许回滚和随后读取原始投影。
    def deny_commit(code, operation, *_):
        if code == sqlite3.SQLITE_TRANSACTION and operation == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    conn.set_authorizer(deny_commit)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            call(
                "patch_metadata",
                items=[
                    {
                        "meme_id": key,
                        "expected_file_hash": "a" * 64,
                        "name": "replacement",
                        "name_mode": "replace",
                    }
                ],
            )
    finally:
        conn.set_authorizer(None)
    assert app.build_manifest.call_count == 2
    assert app.db.get_meme_info(key)["name"] == "original"
    data = json.loads(app.assets.manifest_path.read_bytes())
    assert data["memes"][0]["name"] == "original"
    app.extensions.on_library_changed.assert_not_called()


def test_library_integer_bounds(library):
    _, _, call = library
    high = 2**63
    for args in (
        {"ids": [high]},
        {"after_id": high},
        {"collection_id": high},
        {"exclude_collection_ids": [high]},
    ):
        with pytest.raises(ValueError, match="invalid_service_arguments"):
            call("query", **args)
    with pytest.raises(ValueError, match="invalid_service_arguments"):
        call("export_preview", meme_id=high)
    with pytest.raises(ValueError, match="invalid_service_arguments"):
        call("patch_metadata", items=[{"meme_id": high, "expected_file_hash": "a"}])
    assert call("query", after_id=high - 1)["items"] == []
    assert call("query", ids=[high - 1])["items"] == []


def test_library_validation_and_features(library):
    app, scope, call = library
    host = app.extensions
    read = ["library@1/query", "library@1/export_preview"]
    write = ["library@1/patch_metadata"]

    def features(descriptor):
        return [
            f for f in host._worker_features(descriptor) if f.startswith("library@1/")
        ]

    assert features(scope.descriptor) == read + write
    for permissions, expected in ((["read"], read), (["write"], write), ([], [])):
        assert (
            features(
                {"services": [scope.action], "permissions": {"library": permissions}}
            )
            == expected
        )
    assert features({"permissions": scope.descriptor["permissions"]}) == []
    for args in (
        {"unknown": 1},
        {"ids": [True]},
        {"limit": 201},
        {"after_id": -1},
        {"untagged": 1},
        {"collection_id": 0},
        {"exclude_collection_ids": [1] * 201},
    ):
        with pytest.raises(ValueError, match="invalid_service_arguments"):
            call("query", **args)
    for args in ({"max_edge": 63}, {"format": "gif"}, {"animated_grid": 1}):
        with pytest.raises(ValueError, match="invalid_service_arguments"):
            call("export_preview", meme_id=1, **args)
    for args in (
        {"description": "\0"},
        {"name": "x" * 256},
        {"add_tags": [" "]},
        {"remove_tags": [1]},
        {"name_mode": "append"},
        {"unknown": None},
    ):
        with pytest.raises(ValueError, match="invalid_service_arguments"):
            call(
                "patch_metadata",
                items=[{"meme_id": 1, "expected_file_hash": "a", **args}],
            )
    host.services.bind_library(None, None, None, None)
    assert features(scope.descriptor) == []
    for method in ("query", "export_preview", "patch_metadata"):
        with pytest.raises(ValueError, match="service_unavailable:library@1"):
            call(method)


def test_context_menu_projection():
    row = {
        "id": "inspect",
        "point": "main.context_menu",
        "action": "inspect",
        "when": {"has_selection": True},
    }
    descriptor = {
        "actions": [{"id": "inspect", "execution": "task"}],
        "contributes": [row],
    }
    assert project_points(descriptor, True)["points"] == [
        {**row, "execution": "task", "renderer": "context_menu"}
    ]
