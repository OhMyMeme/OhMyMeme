"""图片准入单一策略的单元约束。"""

import lzma
import struct
import sys
import tracemalloc

import pytest
from PIL import Image

from ohmymeme.adapters.media import gif_stego
from ohmymeme.domain import import_policy
from ohmymeme.domain.import_policy import (
    MAX_EDGE_PX,
    MAX_IMAGE_BYTES,
    MAX_PIXELS,
    check_dimensions,
    extension_for_magic,
    is_stego_gif,
    is_supported_image,
    validate_admission,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
GIF87 = b"GIF87a" + b"\x00" * 16
GIF89 = b"GIF89a" + b"\x00" * 16
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16
BMP = b"BM" + b"\x00" * 16


def test_desktop_stego_decoder_uses_real_synthetic_carrier(tmp_path):
    from ohmymeme.adapters.media.import_decoder import decode_desktop_stego

    original = tmp_path / "source.png"
    carrier = tmp_path / "carrier.gif"
    Image.new("RGB", (2, 2), "red").save(original)
    gif_stego.make_stego_gif(str(original), str(carrier), quiet=True)
    assert decode_desktop_stego(carrier.read_bytes())
    assert decode_desktop_stego(b"not a gif") is None
    assert decode_desktop_stego(b"GIF89aSTG3") is None


def test_stego_cli_encode_decode_roundtrip(tmp_path, monkeypatch):
    # 使用合成图片检验迁移后命令行的两个子命令。
    original = tmp_path / "original.png"
    carrier = tmp_path / "carrier.gif"
    encoded = tmp_path / "encoded.gif"
    restored = tmp_path / "restored.png"
    Image.new("RGB", (3, 3), "red").save(original)
    Image.new("RGB", (3, 3), "red").save(carrier)
    monkeypatch.setattr(
        sys, "argv", ["gif_stego", "encode", str(carrier), str(original), str(encoded)]
    )
    gif_stego.main()
    monkeypatch.setattr(
        sys, "argv", ["gif_stego", "decode", str(encoded), str(restored)]
    )
    gif_stego.main()
    with Image.open(original) as expected, Image.open(restored) as actual:
        assert actual.convert("RGB").tobytes() == expected.convert("RGB").tobytes()


def test_extension_for_magic_covers_every_supported_format():
    # Given: the five formats the library accepts
    # When: their leading bytes are classified
    # Then: each maps to its canonical extension and unknown data to None
    assert extension_for_magic(PNG) == ".png"
    assert extension_for_magic(JPEG) == ".jpg"
    assert extension_for_magic(GIF87) == ".gif"
    assert extension_for_magic(GIF89) == ".gif"
    assert extension_for_magic(WEBP) == ".webp"
    assert extension_for_magic(BMP) == ".bmp"
    assert extension_for_magic(b"<html></html>") is None
    assert extension_for_magic(b"") is None


def test_is_supported_image_matches_magic_detection():
    # Given: supported and unsupported payloads
    # When: support is decided without decoding
    # Then: only known magic passes
    assert all(is_supported_image(data) for data in (PNG, JPEG, GIF89, WEBP, BMP))
    assert not is_supported_image(b"not an image")
    assert not is_supported_image(b"")


def test_validate_admission_reports_empty_oversize_and_unknown():
    # Given: empty, oversized and unknown payloads plus one valid image
    # When: admission is evaluated
    # Then: each failure keeps its stable reason and valid input is admitted
    assert validate_admission(b"") == (False, "empty")
    assert validate_admission(b"\x00" * (MAX_IMAGE_BYTES + 1)) == (False, "too_large")
    assert validate_admission(b"plain text") == (False, "unsupported_type")
    assert validate_admission(PNG) == (True, "")
    assert validate_admission(b"\x00" * MAX_IMAGE_BYTES) == (False, "unsupported_type")


def test_check_dimensions_rejects_edge_pixel_and_invalid_sizes():
    # Given: the documented limits
    # When: boundary sizes are checked
    # Then: 2560 is allowed while 2561, the pixel sum and non-positive values fail
    assert MAX_PIXELS == MAX_EDGE_PX * MAX_EDGE_PX
    assert check_dimensions(MAX_EDGE_PX, MAX_EDGE_PX) == (True, "")
    assert check_dimensions(MAX_EDGE_PX + 1, 10) == (False, "too_large")
    assert check_dimensions(10, MAX_EDGE_PX + 1) == (False, "too_large")
    assert check_dimensions(0, 10) == (False, "invalid_dimensions")
    assert check_dimensions(-1, 10) == (False, "invalid_dimensions")


def test_check_dimensions_enforces_the_total_pixel_budget(monkeypatch):
    # Given: a lower pixel budget than the edge cap can express
    # When: both edges fit but the product does not
    # Then: the pixel rule rejects the size on its own
    monkeypatch.setattr(import_policy, "MAX_PIXELS", 1000)
    assert check_dimensions(40, 30) == (False, "too_large")
    assert check_dimensions(25, 40) == (True, "")


def test_is_stego_gif_only_reads_the_tail_window(monkeypatch):
    # Given: a GIF carrier whose marker sits far from the end
    # When: the probe window is narrower than that distance
    # Then: only tail markers are reported and non-GIF payloads never match
    carrier = GIF89 + b"\x00" * 64
    assert is_stego_gif(carrier + b"STG3" + b"\x01" * 8)
    assert not is_stego_gif(carrier)
    assert not is_stego_gif(PNG + b"STG3")
    assert not is_stego_gif(b"STG3" + carrier)
    monkeypatch.setattr(import_policy, "_STEGO_TAIL_BYTES", 16)
    assert not is_stego_gif(carrier + b"STG3" + b"\x01" * 16)


def test_stego_full_mode_rejects_compression_bomb_without_inflating():
    # Given: an STG3 full-mode payload that claims a tiny length but expands to 20 MiB
    # When: the decoder inflates it
    # Then: it fails fast and never materialises the bomb
    bomb = lzma.compress(b"\x00" * (MAX_IMAGE_BYTES + 4096), preset=0)
    payload = (
        GIF89
        + gif_stego.MAGIC
        + struct.pack("B", gif_stego.MODE_FULL)
        + struct.pack(">I", 8)
        + bomb
    )
    tracemalloc.start()
    with pytest.raises(ValueError):
        gif_stego.decode_bytes(payload)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 4 * 1024 * 1024


def test_stego_declared_length_above_the_byte_cap_is_rejected_before_inflating():
    # Given: a declared raw length beyond the admission cap
    # When: the decoder is asked to inflate it
    # Then: it refuses without touching the compressed stream
    payload = (
        GIF89
        + gif_stego.MAGIC
        + struct.pack("B", gif_stego.MODE_FULL)
        + struct.pack(">I", MAX_IMAGE_BYTES + 1)
        + b"\x00"
    )
    with pytest.raises(ValueError):
        gif_stego.decode_bytes(payload)


def test_stego_lzma_delta_rejects_dimensions_above_the_edge_cap():
    # Given: a delta payload declaring an oversized canvas
    # When: the decoder reads the dimensions
    # Then: it refuses before allocating pixel buffers
    raw = struct.pack(">II", MAX_EDGE_PX + 1, 10) + b"\x00" * 32
    payload = (
        GIF89
        + gif_stego.MAGIC
        + struct.pack("B", gif_stego.MODE_DELTA_LZMA)
        + struct.pack(">I", len(raw))
        + lzma.compress(raw, preset=0)
    )
    with pytest.raises(ValueError):
        gif_stego.decode_bytes(payload)
