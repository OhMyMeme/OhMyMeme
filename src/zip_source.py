"""直接读取 ZIP 中的图片，不解压到用户目录。"""

import re
import zipfile
from pathlib import PurePosixPath

_LIMIT = 64 * 1024 * 1024


# 不信任归档内路径；只传递名称、所属文件夹和图片字节。
def iter_zip(context):
    with zipfile.ZipFile(context.options["archive"]) as archive:
        items = [
            f
            for f in archive.infolist()
            if not f.is_dir() and not f.filename.lower().endswith(".json")
        ]
        context.set_total(len(items))
        for item in items:
            if context.cancelled():
                return
            path = PurePosixPath(item.filename.replace("\\", "/"))
            try:
                if item.file_size > _LIMIT:
                    raise ValueError("单个文件超过 64 MiB")
                with archive.open(item) as fp:
                    data = fp.read(_LIMIT + 1)
                if len(data) > _LIMIT:
                    raise ValueError("单个文件超过 64 MiB")
            except (ValueError, RuntimeError, OSError, zipfile.BadZipFile) as exc:
                context.error(f"{path.name}: {exc}")
                continue
            name = path.stem
            marker = re.fullmatch(r"(?:\d+_)?\[(有名|无名)\](.*)", name)
            if marker:
                name = marker[2].rsplit("__", 1)[0] if marker[1] == "有名" else ""
            yield {"data": data, "name": name, "pack_name": path.parent.name}
