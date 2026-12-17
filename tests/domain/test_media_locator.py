from types import SimpleNamespace
from unittest.mock import Mock

from ohmymeme.adapters.filesystem import media_locator
from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.media_locator import (
    AnimationHeader,
    locate_in,
    resolve_in,
)


def test_resolve_and_locate_with_fallback(tmp_path):
    nested = tmp_path / "nested"
    nested.mkdir()
    image = nested / "a.png"
    image.write_bytes(b"image")
    assert resolve_in(tmp_path, "a.png", "nested") == image
    assert locate_in(tmp_path, "a.png", "nested") == image
    assert locate_in(tmp_path, "a.png", "missing") == image
    assert resolve_in(tmp_path, "../a.png") is None
    assert locate_in(tmp_path, "../a.png") is None


def test_webp_fallback_reuses_existing_path_and_prefers_direct_files(
    tmp_path, monkeypatch
):
    assets = AssetPaths(tmp_path)
    root = assets.cache_dir
    name = "a[1].webp"
    header = b"RIFF\x16\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00"

    def write_webp(path, animated):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(header + bytes([2 if animated else 0]) + bytes(9))

    original = root / "moved" / name
    write_webp(root / "moved" / "a1.webp", False)
    write_webp(original, True)
    (root / "old" / name).mkdir(parents=True)
    scan = Mock(wraps=media_locator._locate_nested)
    monkeypatch.setattr(media_locator, "_locate_nested", scan)
    animated = AnimationHeader(assets)
    row = SimpleNamespace(filename=name, rel_path="old", file_hash="content-hash")

    assert animated(row) is True
    assert animated(row) is True
    scan.assert_called_once_with(root, name)

    root_file = root / name
    write_webp(root_file, False)
    assert animated(row) is False
    root_file.unlink()
    original.unlink()
    assert animated(row) is False
    assert scan.call_count == 2

    write_webp(original, True)
    assert animated(row) is True
    new_root = tmp_path / "new-root"
    write_webp(new_root / "moved" / name, False)
    assets.rebind_cache(new_root)
    assert animated(row) is False
    assert scan.call_count == 4

    # 旧目录失效时仍按合法文件名回退，但不能跟随越界路径。
    row.rel_path = "../cache/moved"
    assert animated(row) is False
    write_webp(new_root / "moved" / name, True)
    assert animated(row) is True
    row.filename = "../cache/moved/" + name
    assert animated(row) is False


def test_recursive_lookup_excludes_root_delete_stage(tmp_path):
    staged = tmp_path / f".delete-{'a' * 32}.tmp" / "nested" / "meme.png"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(b"staged")
    assert locate_in(tmp_path, staged.name, "old") is None

    visible = tmp_path / ".delete-other.tmp" / staged.name
    visible.parent.mkdir()
    visible.write_bytes(b"visible")
    assert locate_in(tmp_path, visible.name, "old") == visible
