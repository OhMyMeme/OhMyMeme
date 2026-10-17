import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT.parents[1] / "packages/plugin-sdk/src"))


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    # 静态和 mock 单元回归禁止真实网络及子进程。
    for owner, name, label in (
        (socket, "getaddrinfo", "DNS"), (socket.socket, "connect", "socket"),
        (subprocess, "Popen", "Popen"),
    ):
        monkeypatch.setattr(owner, name, Mock(side_effect=AssertionError(label)))
