import io
import sys
from contextlib import nullcontext
from unittest.mock import Mock

from PIL import Image

from ohmymeme.adapters.platform import clipboard


# 用假 AppKit 核验原始动画、首帧和写入失败的返回值。
def test_native_image_representations(tmp_path, monkeypatch):
    kit = Mock(NSPasteboardTypePNG="png", NSPasteboardTypeTIFF="tiff")
    foundation = Mock()
    foundation.NSData.dataWithBytes_length_.side_effect = lambda data, n: data[:n]
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    monkeypatch.setitem(sys.modules, "AppKit", kit)
    monkeypatch.setitem(sys.modules, "objc", Mock(autorelease_pool=nullcontext))
    item = kit.NSPasteboardItem.alloc().init()
    board = kit.NSPasteboard.generalPasteboard()
    path = tmp_path / "image.bin"
    Image.new("RGB", (2, 2), "red").save(
        path, "GIF", save_all=True, append_images=[Image.new("RGB", (2, 2), "blue")]
    )
    assert clipboard._copy_image_macos(path, ".bin")
    board.writeObjects_.assert_called_once_with([item])
    data = {kind: raw for (raw, kind), _ in item.setData_forType_.call_args_list}
    assert data["com.compuserve.gif"] == path.read_bytes()
    for fmt in ("png", "tiff"):
        with Image.open(io.BytesIO(data[fmt])) as frame:
            assert frame.format == fmt.upper()
            assert frame.getpixel((0, 0)) == (255, 0, 0, 255)
    board.writeObjects_.return_value = False
    assert not clipboard._copy_image_macos(path, ".bin")
    board.reset_mock()
    item.setData_forType_.return_value = False
    assert not clipboard._copy_image_macos(path, ".bin")
    board.clearContents.assert_not_called()
