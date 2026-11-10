import os
import tempfile
from contextlib import contextmanager
from urllib.parse import unquote, urlparse

from ohmymeme.adapters.network.fetch_policy import FetchError, validate_image_bytes


def local_image_path(value):
    """识别本地文件 URL 和已有本地路径。"""
    if value.startswith("file://"):
        path = unquote(urlparse(value).path)
        return path.lstrip("/") if len(path) > 3 and path[2] == ":" else path
    if (
        value.startswith("/") or (len(value) > 2 and value[1] == ":")
    ) and os.path.isfile(value):
        return value
    return None


@contextmanager
def downloaded_image(fetch, url):
    """通过受控 fetch 下载并在上下文结束时清理临时文件。"""
    _, extension = os.path.splitext(urlparse(url).path)
    extension = extension.lower() if extension else ""
    need_type = extension not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
    path = final_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".download") as temp:
            path = temp.name
        try:
            data = fetch(url, image=True)
            if need_type:
                extension = validate_image_bytes(data)
        except FetchError as error:
            raise RuntimeError(f"下载失败: {error}") from error
        with open(path, "wb") as output:
            output.write(data)
        final_path = path + extension
        os.rename(path, final_path)
        yield final_path
    finally:
        for candidate in (path, final_path):
            if candidate:
                try:
                    os.unlink(candidate)
                except OSError:
                    pass
