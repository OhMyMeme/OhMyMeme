import hashlib
import os
import tempfile
from contextlib import contextmanager


@contextmanager
def clipboard_import_source():
    """读取剪贴板并在上下文内提供可导入的临时文件。"""
    from PIL import ImageGrab

    try:
        clip = ImageGrab.grabclipboard()
    except Exception as error:
        raise RuntimeError("读取剪贴板失败") from error
    if clip is None:
        raise ValueError("剪贴板中没有图片")
    if isinstance(clip, list):
        paths = [path for path in clip if os.path.isfile(path)]
        if not paths:
            raise ValueError("剪贴板中没有图片文件")
        yield paths, None
        return
    path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as output:
            path = output.name
        clip.save(path, "PNG")
        digest = hashlib.sha256()
        with open(path, "rb") as source:
            for chunk in iter(lambda: source.read(65536), b""):
                digest.update(chunk)
        yield [path], digest.hexdigest()
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
