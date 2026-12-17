import pytest

from ohmymeme.adapters.sqlite.library import MemeDbLibraryPort
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.library_queries import (
    LibraryQueries,
    validate_gallery_options,
)


@pytest.fixture
def gallery(tmp_path):
    # 直接构造已识别与未识别的 SQLite 记录，查询测试不依赖媒体解码。
    database = MemeDB(tmp_path / "gallery.db")
    try:
        with database.write_unit() as conn:
            conn.executemany(
                "INSERT INTO memes (filename, original_name, is_animated, "
                "file_size, created_at, sort_order) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("still.GIF", "Bravo", 0, 10, "2026-12-14", 1),
                    ("moving.webp", "Echo", 1, 30, "2026-12-15", 4),
                    ("frames.png", "delta", 1, 20, "2026-12-13", 2),
                    ("unknown.JPG", "Foxtrot", None, 40, "2026-12-12", 0),
                    ("bitmap.bmp", "alpha", 0, 10, "2026-12-11", 3),
                    ("still.JPEG", "Charlie", 0, 50, "2026-12-10", 5),
                ],
            )
        for meme_id in (1, 2, 4):
            database.toggle_favorite(meme_id)
        for meme_id in (1, 3, 4):
            database.set_meme_tags(meme_id, ["shared", "cat"])
        yield LibraryQueries({}, MemeDbLibraryPort(database)), database
    finally:
        database.close()


def _ids(rows):
    return [row["id"] for row in rows]


def test_picker_covers_follow_direct_order_and_shared_memberships(gallery):
    # 纯目录不借子组封面，同一张图可以同时属于两个贴纸包。
    queries, database = gallery
    root = database.create_collection("批次")
    a = database.create_collection("甲", root)
    b = database.create_collection("乙", root)
    database.set_collection_members(a, [1, 2])
    database.set_collection_members(b, [1])
    database.reorder_collection_members(a, [2, 1])
    with database.write_unit() as conn:
        conn.execute("UPDATE memes SET stego_of_hash='' WHERE id=2")
    groups = {group["id"]: group for group in queries.picker_groups()}
    assert groups[root]["cover"] is None
    assert groups[a]["parent_id"] == root
    assert groups[a]["cover"] == 2
    assert groups[a]["cover_filename"] == "moving.webp"
    assert groups[b]["cover"] == 1
    assert set(queries.picker_memberships(1)) == {a, b}


def test_gallery_priorities_are_applied_before_pagination(gallery):
    queries, _ = gallery
    animated = {"field": "animated", "value": True, "enabled": True}
    favorite = {"field": "favorite", "value": True, "enabled": True}
    options = {"priorities": [animated, favorite, {**animated, "value": False}]}
    assert [
        meme_id
        for offset in range(0, 6, 2)
        for meme_id in _ids(
            queries.search_memes(offset=offset, limit=2, options=options)
        )
    ] == [2, 3, 1, 5, 6, 4]
    assert queries.count_memes(options=options) == 6
    flags = {row["id"]: row["is_animated"] for row in queries.search_memes()}
    assert flags[1] is False and flags[2] is True and flags[3] is True
    assert _ids(queries.get_init_data("#000000", options)["memes"]) == [
        2,
        3,
        1,
        5,
        6,
        4,
    ]

    options["priorities"] = [favorite, {**animated, "value": False}]
    assert _ids(queries.search_memes(options=options)) == [1, 2, 4, 5, 6, 3]
    assert _ids(queries.search_memes()) == [4, 1, 3, 5, 2, 6]


@pytest.mark.parametrize(
    ("mode", "direction", "expected"),
    [
        ("time", "desc", [2, 1, 3, 4, 5, 6]),
        ("name", "asc", [5, 1, 6, 3, 2, 4]),
        ("size", "asc", [1, 5, 3, 2, 4, 6]),
        ("size", "desc", [6, 4, 2, 3, 1, 5]),
    ],
)
def test_gallery_alternate_sort_modes(gallery, mode, direction, expected):
    queries, _ = gallery
    options = {"mode": mode, "direction": direction}
    assert _ids(queries.search_memes(options=options)) == expected


def test_gallery_filters_share_search_count_and_preserve_manual_orders(gallery):
    queries, database = gallery
    parent = database.create_collection("pets")
    child = database.create_collection("cats", parent)
    for meme_id in (1, 4, 6):
        database.add_to_collection(meme_id, parent)
    database.add_to_collection(3, child)
    database.reorder_collection_members(parent, [6, 1, 4])

    options = {
        "filters": {
            "animated": False,
            "favorite": True,
            "tagged": True,
            "formats": ["jpeg", "gif", "jpeg"],
        },
    }
    assert queries.count_memes("cat", ["shared", "cat"], parent, options) == 1
    assert _ids(
        queries.search_memes("cat", ["shared", "cat"], parent, 0, 1, options)
    ) == [1]
    assert (
        queries.search_memes("missing", ["shared", "cat"], parent, options=options)
        == []
    )
    assert queries.count_memes("cat", ["missing"], parent, options) == 0
    assert _ids(queries.search_memes(collection_id=parent)) == [3, 6, 1, 4]

    options = {
        "filters": {"favorite": False, "tagged": False, "formats": ["jpeg", "other"]}
    }
    assert _ids(queries.search_memes(options=options)) == [5, 6]
    assert queries.count_memes(options=options) == 2
    assert queries.count_memes(collection_id=-2, options=options) == 0
    assert _ids(queries.search_memes(collection_id=-4, options=options)) == [5]

    options = {
        "priorities": [
            {"field": "grouped", "value": False, "enabled": True},
            {"field": "tagged", "value": True, "enabled": True},
            {"field": "favorite", "value": True, "enabled": False},
        ],
    }
    assert _ids(queries.search_memes(options=options)) == [5, 2, 4, 1, 3, 6]
    assert _ids(queries.search_memes()) == [4, 1, 3, 5, 2, 6]


def test_recent_filters_preserve_use_order_and_count_before_paging(gallery):
    queries, database = gallery
    with database.write_unit() as conn:
        conn.executemany(
            "INSERT INTO recent_uses (meme_id, used_at) VALUES (?, ?)",
            [
                (1, "2026-12-15"),
                (2, "2026-12-14"),
                (3, "2026-12-16"),
                (4, "2026-12-16"),
            ],
        )
    options = {
        "mode": "size",
        "direction": "desc",
        "priorities": [{"field": "animated", "value": False, "enabled": True}],
        "filters": {"tagged": True, "formats": ["gif", "png"]},
    }
    assert queries.count_memes("cat", ["shared"], -3, options) == 2
    assert _ids(queries.search_memes("cat", ["shared"], -3, 0, 1, options)) == [3]
    assert _ids(queries.search_memes("cat", ["shared"], -3, 1, 1, options)) == [1]
    assert queries.count_memes("missing", ["shared"], -3, options) == 0
    assert _ids(queries.search_memes("missing", ["missing"], -3)) == [4, 3, 1, 2]


@pytest.mark.parametrize(
    "options",
    [
        [],
        {"unknown": True},
        {"mode": "name; SELECT 1"},
        {"direction": None},
        {"priorities": {}},
        {"priorities": [{"field": "grouped", "enabled": True, "value": 1}]},
        {"priorities": [{"field": "grouped", "value": True}]},
        {"filters": None},
        {"filters": {"grouped": True}},
        {"filters": {"animated": 0}},
        {"filters": {"formats": "gif"}},
        {"filters": {"formats": ["bmp"]}},
    ],
)
def test_gallery_options_strictly_reject_invalid_input(options):
    with pytest.raises(ValueError):
        validate_gallery_options(options)
