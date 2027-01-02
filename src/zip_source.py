"""直接读取 ZIP 中的图片，不解压到用户目录。"""

import hashlib
import json
import zipfile
from pathlib import PurePosixPath

_LIMIT = 64 * 1024 * 1024


_MANIFEST_LIMIT = 8 * 1024 * 1024


# 只按导出清单中的归档路径和内容摘要回读原名，不猜测文件名标记。
def _manifest_names(archive):
    try:
        info = archive.getinfo("metadata.json")
        if info.file_size > _MANIFEST_LIMIT:
            return {}
        with archive.open(info) as stream:
            doc = json.loads(stream.read(_MANIFEST_LIMIT + 1))
    except (KeyError, ValueError, RuntimeError, OSError, zipfile.BadZipFile):
        return {}
    if not isinstance(doc, dict) or doc.get("version") != 1:
        return {}
    rows = doc.get("items")
    if not isinstance(rows, list) or doc.get("count") != len(rows):
        return {}
    names = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        pack, filename, digest, name = (
            row.get(key) for key in ("pack", "filename", "sha256", "name")
        )
        if not all(isinstance(v, str) for v in (pack, filename, digest, name)):
            continue
        path = f"{pack}/{filename}" if pack else filename
        names[path] = (digest, name)
    return names


# 不信任归档内路径；只传递名称、所属文件夹和图片字节。
def iter_zip(context):
    with zipfile.ZipFile(context.options["archive"]) as archive:
        names = _manifest_names(archive)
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
            entry = names.get(item.filename)
            if entry and hashlib.sha256(data).hexdigest() == entry[0]:
                name = entry[1]
            yield {"data": data, "name": name, "pack_name": path.parent.name}
