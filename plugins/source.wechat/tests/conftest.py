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
    # 包内回归绝不触及真实 DNS、HTTP、辅助程序或微信账号。
    for owner, name, label in (
        (socket, "getaddrinfo", "DNS"), (socket.socket, "connect", "socket"),
        (subprocess, "Popen", "Popen"),
    ):
        monkeypatch.setattr(owner, name, Mock(side_effect=AssertionError(label)))
    import ohmymeme_plugin_wechat as wx
    monkeypatch.setattr(wx.platform, "system", lambda: "Windows")
