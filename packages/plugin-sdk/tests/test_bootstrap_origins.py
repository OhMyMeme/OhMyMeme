import json
import sys
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path
from types import SimpleNamespace

import pytest
from ohmymeme_plugin_sdk import bootstrap, worker
from ohmymeme_plugin_sdk.rpc import RpcError
from ohmymeme_plugin_sdk.worker import ImportBoundary, check_module_origins


# 合成 embeddable runtime：可执行文件与原生扩展同目录，stdlib 为同目录 zip。
def runtime_layout(tmp_path):
    runtime = tmp_path / "runtime"
    python = runtime / "python"
    python.mkdir(parents=True)
    (python / "python.exe").write_bytes(b"MZ")
    (python / "python312.zip").write_bytes(b"PK\x03\x04")
    (runtime / "executor").mkdir()
    payload = tmp_path / "payload"
    (payload / "site-packages").mkdir(parents=True)
    document = {
        "schema_version": 1,
        "python_version": "%d.%d" % sys.version_info[:2],
        "executable": "python/python.exe",
        "sdk_root": "executor",
        "stdlib_paths": ["python/python312.zip"],
    }
    (runtime / "runtime.json").write_text(json.dumps(document), "utf-8")
    return runtime, payload


# 解释器目录排在 stdlib 之后、SDK 与插件 payload 之前，且进入 sys.path。
def test_configure_appends_interpreter_directory(tmp_path, monkeypatch):
    runtime, payload = runtime_layout(tmp_path)
    python = runtime / "python"
    streams = SimpleNamespace(
        version_info=sys.version_info,
        flags=SimpleNamespace(isolated=1, no_site=1),
        executable=str(python / "python.exe"),
        path=["host"],
    )
    monkeypatch.setattr(bootstrap, "sys", streams)
    paths, handles = bootstrap.configure(runtime, payload)
    assert paths == [
        str((python / "python312.zip").resolve()),
        str(python.resolve()),
        str((runtime / "executor").resolve()),
        str((payload / "site-packages").resolve()),
    ]
    assert streams.path == paths
    assert handles == []


# 冻结/内建模块与解释器同目录原生扩展放行，来源不经 __file__ 判定。
def test_origins_allow_frozen_builtin_and_native(tmp_path, monkeypatch):
    runtime, payload = runtime_layout(tmp_path)
    python = (runtime / "python").resolve()
    library = python / "Lib"
    library.mkdir()
    native = python / "_socket.pyd"
    native.write_bytes(b"")
    modules = {
        "unit_frozen_demo": SimpleNamespace(
            __file__=str(library / "abc.py"),
            __spec__=SimpleNamespace(origin="frozen"),
        ),
        "unit_builtin_demo": SimpleNamespace(
            __file__=str(tmp_path / "sys.py"),
            __spec__=SimpleNamespace(origin="built-in"),
        ),
        "unit_native_demo": SimpleNamespace(__file__=str(native)),
        "unit_stdlib_demo": SimpleNamespace(
            __file__=str(python / "python312.zip" / "json" / "__init__.py")
        ),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(worker, "sys", SimpleNamespace(modules=modules))
    check_module_origins(
        payload, runtime / "executor", [python / "python312.zip"], python
    )
    with pytest.raises(RpcError, match="environment_contaminated"):
        check_module_origins(payload, runtime / "executor", [python / "python312.zip"])


# interpreter_dir 下的 site-packages 与 runtime 外文件仍被拒绝。
@pytest.mark.parametrize(
    "relative",
    [
        "site-packages/outside_demo.py",
        "Lib/site-packages/outside_demo.py",
        "Scripts/outside_demo.py",
    ],
)
def test_origins_reject_nested_install_roots(tmp_path, monkeypatch, relative):
    runtime, payload = runtime_layout(tmp_path)
    python = (runtime / "python").resolve()
    target = python / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("", "utf-8")
    modules = {"unit_nested_demo": SimpleNamespace(__file__=str(target))}
    monkeypatch.setitem(sys.modules, "unit_nested_demo", modules["unit_nested_demo"])
    monkeypatch.setattr(worker, "sys", SimpleNamespace(modules=modules))
    with pytest.raises(RpcError, match="environment_contaminated"):
        check_module_origins(
            payload, runtime / "executor", [python / "python312.zip"], python
        )


# 不在 runtime 内的宿主文件模块照旧拒绝。
def test_origins_reject_outside_runtime(tmp_path, monkeypatch):
    runtime, payload = runtime_layout(tmp_path)
    outside = tmp_path / "host_module.py"
    outside.write_text("", "utf-8")
    modules = {"unit_outside_demo": SimpleNamespace(__file__=str(outside))}
    monkeypatch.setitem(sys.modules, "unit_outside_demo", modules["unit_outside_demo"])
    monkeypatch.setattr(worker, "sys", SimpleNamespace(modules=modules))
    with pytest.raises(RpcError, match="environment_contaminated"):
        check_module_origins(
            payload,
            runtime / "executor",
            [runtime / "python" / "python312.zip"],
            runtime / "python",
        )


# 用当前解释器识别的原生扩展后缀验证来源，不加载占位文件。
def test_import_boundary_accepts_native_extension_origin(tmp_path, monkeypatch):
    python = tmp_path / "python"
    python.mkdir()
    native = python / ("native_stub" + EXTENSION_SUFFIXES[0])
    native.write_bytes(b"")
    monkeypatch.syspath_prepend(str(python))
    boundary = ImportBoundary([python])
    spec = boundary.find_spec("native_stub")
    assert spec is not None
    assert Path(spec.origin).resolve() == native.resolve()
