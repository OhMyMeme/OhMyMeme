"""共享测试夹具：每个用例独立的 data_dir 与 Container。"""

import pytest

from ohmymeme.composition.container import Container


@pytest.fixture
def data_root(tmp_path):
    """返回一个空的临时数据根。"""
    root = tmp_path / "data"
    root.mkdir()
    return root


@pytest.fixture
def container(data_root):
    """返回隔离的 Container，用例结束后关闭。"""
    instance = Container(data_root)
    try:
        yield instance
    finally:
        instance.close()
