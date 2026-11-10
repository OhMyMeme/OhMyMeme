"""journal 共用原子发布原语，不包含各用例的恢复阶段机。"""

import json
import os
import tempfile
from pathlib import Path


def atomic_json_write(path: Path, data: object) -> None:
    # 先完成序列化，再创建独占临时文件，异常只回收本次临时文件。
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
