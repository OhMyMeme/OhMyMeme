import sys
from pathlib import Path

_SDK_SRC = str(Path(__file__).resolve().parents[1] / "src")
_ADDED = _SDK_SRC not in sys.path
if _ADDED:
    sys.path.insert(0, _SDK_SRC)


# 仅恢复当前 pytest 进程由本测试添加的包路径。
def pytest_unconfigure(config):
    if _ADDED and _SDK_SRC in sys.path:
        sys.path.remove(_SDK_SRC)
