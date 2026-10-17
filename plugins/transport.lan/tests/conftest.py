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
    # 包内全部网络/Popen 均为显式 mock，连回环 socket 也禁止。
    for owner, name in (
        (socket, "socket"), (socket, "socketpair"),
        (socket, "getaddrinfo"), (socket, "create_connection"),
        (subprocess, "Popen"),
    ):
        monkeypatch.setattr(owner, name, Mock(side_effect=AssertionError("offline")))
