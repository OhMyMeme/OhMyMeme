from ohmymeme.adapters.filesystem.media_locator import locate_in, resolve_in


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
