"""桌面导入路径到当前组合根 sink 的适配入口。"""

import os
from pathlib import Path

from ohmymeme.ports.imports import ImportPath


def import_paths(webui, file_paths, names=None):
    """通过当前 Container 的导入服务导入路径。"""

    requests = []
    for index, source in enumerate(file_paths):
        name = (
            names[index]
            if names and index < len(names)
            else os.path.splitext(os.path.basename(source))[0]
        )
        requests.append(ImportPath(Path(source), name))
    sink = webui._container.create_import_sink(webui._decode_stego)
    result = sink.import_batch(requests)
    return {"ids": list(result.imported_ids), "rejected": result.rejected}
