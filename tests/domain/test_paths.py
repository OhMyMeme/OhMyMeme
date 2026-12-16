import pytest

from ohmymeme.adapters.filesystem.assets import is_safe_dir as exported_is_safe_dir
from ohmymeme.domain.paths import (
    is_delete_stage,
    is_portable_filename,
    is_safe_dir,
    is_safe_filename,
    is_safe_relative_dir,
)


def test_delete_stage_matches_only_the_generated_name():
    name = f".delete-{'a01b' * 8}.tmp"
    assert is_delete_stage(name)
    for other in (name.upper(), name[:-5] + ".tmp", name + "\n", f"a/{name}", None):
        assert not is_delete_stage(other)


def test_assets_reexports_the_shared_path_rules():
    # Given: 文件适配器向现有调用方提供共享路径规则
    # When: 比较导入对象
    # Then: 重导出的就是 domain 规则本身，而不是副本
    assert exported_is_safe_dir is is_safe_dir


@pytest.mark.parametrize(
    "value",
    ("a.png", "分组.png", "a.b.c", "x" * 64),
)
def test_safe_filename_accepts_portable_names(value):
    assert is_safe_filename(value)


@pytest.mark.parametrize(
    "value",
    ("", ".", "..", ".hidden", "/abs.png", "a/b.png", "a\\b.png", "~x.png", 1, None),
)
def test_safe_filename_still_rejects_unsafe_names(value):
    # Given: 既有读取准入拒绝的名字
    # When: 校验文件名
    # Then: 结果不变
    assert not is_safe_filename(value)


@pytest.mark.parametrize(
    "value",
    ("", "a", "a/b", "分组/子组", "x" * 64, "a" * 64 + "/" + "b" * 64),
)
def test_safe_dir_accepts_root_and_nested_segments(value):
    # Given: 既有允许的相对目录
    # When: 校验目录串
    # Then: 结果不变
    assert is_safe_dir(value)


@pytest.mark.parametrize(
    "value",
    (
        "/abs",
        "/",
        "a/",
        "a//b",
        ".",
        "..",
        "../a",
        "a/../b",
        ".hidden",
        "a/.hidden",
        "a/b\\c",
        "a\\b",
        "C:",
        "C:/x",
        "a:b",
        "a/CON",
        "a.",
        "a ",
        "a/*",
        "x" * 65,
        "a" * 64 + "/" + "b" * 65,
        "a" * 130 + "/" + "b" * 130,
        "bad\nname",
        "bad\x7fname",
        123,
        None,
    ),
)
def test_safe_dir_rejects_traversal_and_illegal_shapes(value):
    # Given: 既有拒绝的目录串
    # When: 校验目录串
    # Then: 结果不变
    assert not is_safe_dir(value)


@pytest.mark.parametrize(
    "value",
    ("a.png", "console.png", "分组.png", "a_b-c.png", "COM10.png"),
)
def test_portable_filename_accepts_writable_names(value):
    # Given: 跨平台可写入的名字
    # When: 按可移植规则校验
    # Then: 允许写入
    assert is_portable_filename(value)


@pytest.mark.parametrize(
    "value",
    (
        "CON",
        "con",
        "CON.txt",
        "PRN.png",
        "AUX",
        "NUL.log",
        "COM1",
        "LPT9.dat",
        "a.",
        "a ",
        "x:y",
        "bad\nname",
        "bad\x7fname",
        ".hidden",
        "",
    ),
)
def test_portable_filename_rejects_reserved_and_unportable_names(value):
    # Given: Windows 保留名、ADS、尾随点/空格或控制字符
    # When: 按可移植规则校验
    # Then: 拒绝写入与迁移
    assert not is_portable_filename(value)
    assert not is_safe_filename(value)


@pytest.mark.parametrize("value", ("", "a", "a/b", "分组/子组", "CONSOLE/a"))
def test_safe_relative_dir_accepts_portable_relative_paths(value):
    # Given: 可移植的 POSIX 相对目录
    # When: 校验相对目录
    # Then: 允许
    assert is_safe_relative_dir(value)


@pytest.mark.parametrize(
    "value",
    (
        "../x",
        "/abs",
        "a//b",
        "a/CON",
        "a/con.txt",
        "a/.hidden",
        "a\\b",
        "a/",
        "a:b",
        "a.",
        "a ",
        "a/\x01b",
        123,
        None,
    ),
)
def test_safe_relative_dir_rejects_traversal_and_unportable_segments(value):
    # Given: 越界、空段或不可移植的目录段
    # When: 校验相对目录
    # Then: 拒绝
    assert not is_safe_relative_dir(value)
