import threading
import time

import pytest
from PIL import Image

from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.media_locator import media_file_version
from ohmymeme.adapters.media.import_decoder import inspect_animation
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.library.animation import AnimationIndex
from ohmymeme.application.library.transactions import LibraryWriteGate
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.domain.sync import TaskKind


def write_image(path, animated):
    first = Image.new("RGB", (4, 4), "black")
    second = Image.new("RGB", first.size, "white")
    first.save(path, save_all=animated, append_images=[second] if animated else [])


def wait_for_index(index):
    timeout = time.monotonic() + 5
    while index.status()["running"]:
        assert time.monotonic() < timeout
        time.sleep(0.01)
    return index.status()


@pytest.fixture
def services(tmp_path):
    database = MemeDB(tmp_path / "memes.db")
    assets = AssetPaths(tmp_path)
    assets.cache_dir.mkdir()
    operations = OperationCoordinator()
    gate = LibraryWriteGate(tmp_path)
    try:
        yield database, assets, operations, gate
    finally:
        operations.shutdown()
        database.close()
        gate.close()


def test_index_classifies_real_frames_and_retries_invalidated_files(services):
    database, assets, operations, gate = services
    index = AnimationIndex(
        database, assets, inspect_animation, media_file_version, operations, gate
    )
    index._BATCH_SIZE = 2
    for name, animated in (
        ("single.gif", False),
        ("animated.gif", True),
        ("animated.webp", True),
        ("animated.png", True),
        ("static.png", False),
    ):
        write_image(assets.resolve(name), animated)
        database.add_meme(name, file_hash=name)
    assets.resolve("broken.gif").write_bytes(b"GIF89a")
    database.add_meme("broken.gif")
    database.add_meme("missing.gif")

    assert index.status() == {"running": False, "remaining": 7, "processed": 0}
    index.start()
    assert wait_for_index(index) == {"running": False, "remaining": 2, "processed": 5}
    assert database.get_by_filename("single.gif")["is_animated"] == 0
    assert database.get_by_filename("animated.gif")["is_animated"] == 1
    assert database.get_by_filename("animated.webp")["is_animated"] == 1
    assert database.get_by_filename("animated.png")["is_animated"] == 1
    assert database.get_by_filename("static.png")["is_animated"] == 0
    assert database.get_by_filename("broken.gif")["is_animated"] is None

    row = database.get_by_filename("single.gif")
    write_image(assets.resolve("single.gif"), True)
    with gate.mutation("library.folder.scan"):
        assert index.invalidate_changed() == 1
    assert database.get_by_filename("single.gif")["is_animated"] is None
    index.start()
    assert wait_for_index(index) == {"running": False, "remaining": 2, "processed": 1}
    updated = database.get_by_filename("single.gif")
    assert updated["is_animated"] == 1
    assert updated["updated_at"] == row["updated_at"]
    database.update_meme(row["id"], file_hash="different hash")
    assert database.get_by_filename("single.gif")["is_animated"] is None


def test_index_can_be_cancelled_before_writing_batch(services):
    database, assets, operations, gate = services
    write_image(assets.resolve("first.gif"), False)
    database.add_meme("first.gif")
    write_image(assets.resolve("animated.gif"), True)
    database.add_meme("animated.gif")
    entered = threading.Event()
    resume = threading.Event()

    def inspect(path):
        if path.name == "first.gif":
            return False
        entered.set()
        assert resume.wait(5)
        return inspect_animation(path)

    index = AnimationIndex(
        database, assets, inspect, media_file_version, operations, gate
    )
    index._BATCH_SIZE = 1
    try:
        index.start()
        assert entered.wait(5)
        assert database.unknown_animation_count() == 2
        assert index.status()["remaining"] == 1
        assert index.start()["running"]
        operations.cancel(TaskKind.ANIMATION_INDEX)
    finally:
        resume.set()

    assert wait_for_index(index) == {"running": False, "remaining": 2, "processed": 0}
    assert not operations.shutdown().shutdown_blocked
