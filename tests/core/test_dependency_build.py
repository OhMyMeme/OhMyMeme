import hashlib
import json
import os
import sys
import time
import zipfile
from pathlib import Path

import pytest

from ohmymeme.core.plugins.dependency_build import build_wheel
from ohmymeme.core.plugins.dependency_install import prepare_dependencies
from ohmymeme.core.plugins.dependency_materializer import DependencyError
from ohmymeme.core.plugins.package_store import PackageStore
from ohmymeme.core.plugins.runtime import process_tree

TAG = "py3-none-any"
OUTPUT = "demo-1.0-py3-none-any.whl"

PRELUDE = """import os
import shutil
import sys
import time
import zipfile
from pathlib import Path


def option(name):
    args = sys.argv[1:]
    return args[args.index(name) + 1]


def source():
    return Path(__file__).resolve().parent.parent / "template.whl"


def copy_output():
    out = Path(option("--output-dir"))
    out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source(), out / option("--wheel"))
"""

SUCCESS_SCRIPT = PRELUDE + "\ncopy_output()\n"


# 计算测试文件摘要。
def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# 生成最小合规的 wheel 成员集合。
def wheel_members(distribution="demo", version="1.0", module="demo"):
    dist_info = f"{distribution}-{version}.dist-info"
    return {
        f"{module}/__init__.py": "VALUE = 1\n",
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {distribution}\nVersion: {version}\n"
        ),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\n"
            "Root-Is-Purelib: true\nTag: py3-none-any\n"
        ),
        f"{dist_info}/RECORD": "",
    }


# 写入合成 wheel 并返回路径。
def write_wheel(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in wheel_members().items():
            archive.writestr(name, value)
    return path


# 写入构建脚本并返回路径。
def write_script(plugin, body, relative="scripts/build.py"):
    path = Path(plugin) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, "utf-8")
    return path


# 构造带模板 wheel 与脚本的插件目录。
def plugin_dir(tmp_path, body=SUCCESS_SCRIPT):
    plugin = tmp_path / "acme.build"
    plugin.mkdir()
    write_wheel(plugin / "template.whl")
    write_script(plugin, body)
    return plugin


# 生成构建声明，可覆盖字段。
def build_row(**overrides):
    row = {
        "tag": TAG,
        "script": "scripts/build.py",
        "output": OUTPUT,
        "timeout_seconds": 60,
        "requires_toolchain": False,
    }
    row.update(overrides)
    return row


# 生成指向期望摘要的锁行。
def lock_row(sha256, filename=OUTPUT):
    return {
        "distribution": "demo",
        "version": "1.0",
        "filename": filename,
        "sha256": sha256,
        "tag": TAG,
    }


# 以测试进程的 Python 启动一次构建。
def run_build(plugin, tmp_path, **overrides):
    options = {
        "prepared_dir": plugin,
        "build_row": build_row(),
        "lock_row": lock_row(digest(plugin / "template.whl")),
        "python_executable": sys.executable,
        "workspace_parent": tmp_path / "work",
        "confirm": lambda info: True,
        "deliver_dir": tmp_path / "deliver",
    }
    options.update(overrides)
    return build_wheel(**options)


# 构造只声明依赖物化与构建入口的描述符。
def dependency_descriptor(rows):
    return {
        "schema_version": 2,
        "id": "acme.build",
        "version": "1.0.0",
        "display_name": "构建依赖扩展",
        "engines": {"host_api": {"min": 2, "max_exclusive": 3}},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v2",
                "name": "acme.build",
                "value": "acme_build:create_plugin",
            },
            "payloads": [{"tag": TAG, "root": f"payloads/{TAG}"}],
            "dependencies": {"lock": "dependencies.lock", "build": rows},
        },
        "settings": {"version": 1, "schema": "schemas/settings.json"},
        "actions": [],
        "contributes": [
            {
                "id": "settings",
                "slot": "settings",
                "label": "设置",
                "view": {"kind": "iframe", "entry": "ui/index.html"},
                "actions": [],
            }
        ],
    }


# 直接写出只带锁、脚本与模板的依赖 ZIP。
def manual_archive(path, document, rows, files):
    entries = {
        "plugin.json": json.dumps(document, ensure_ascii=False, indent=2),
        "schemas/settings.json": '{"type":"object","properties":{}}',
        "ui/index.html": "<p>settings</p>",
        "dependencies.lock": json.dumps(
            {"schema_version": 1, "wheels": rows}, indent=2
        ),
    }
    entries.update(files)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name in sorted(entries):
            archive.writestr(name, entries[name])
    return path


# 未确认时不得创建进程或工作区。
def test_unconfirmed_build_creates_no_process(tmp_path):
    plugin = plugin_dir(tmp_path)
    calls = []

    # 任何启动尝试都必须暴露为断言失败。
    def spawn(argv, env, cwd=None):
        calls.append(argv)
        raise AssertionError("spawn must not run")

    with pytest.raises(DependencyError) as error:
        run_build(plugin, tmp_path, confirm=lambda info: False, spawn=spawn)
    assert error.value.reason == "build_required"
    assert error.value.message == "not_confirmed"
    assert calls == []
    assert not (tmp_path / "work").exists()
    assert not (tmp_path / "deliver").exists()


# 确认后成功交付并清理工作区，同时校验确认信息字段。
def test_confirmed_build_delivers_wheel(tmp_path):
    plugin = plugin_dir(tmp_path)
    infos = []

    # 记录确认信息并批准构建。
    def confirm(info):
        infos.append(info)
        return True

    result = run_build(plugin, tmp_path, confirm=confirm)
    assert result == tmp_path / "deliver" / OUTPUT
    assert result.read_bytes() == (plugin / "template.whl").read_bytes()
    assert list((tmp_path / "work").iterdir()) == []
    info = infos[0]
    assert set(info) == {
        "plugin_dir",
        "script",
        "script_sha256",
        "tag",
        "timeout_seconds",
        "requires_toolchain",
        "output",
    }
    assert info["plugin_dir"] == plugin.name
    assert info["script"] == "scripts/build.py"
    assert info["script_sha256"] == digest(plugin / "scripts/build.py")
    assert info["tag"] == TAG
    assert info["timeout_seconds"] == 60
    assert info["requires_toolchain"] is False
    assert info["output"] == OUTPUT


# 确认后构建的 wheel 可完成整条 payload 物化与提交。
def test_prepare_dependencies_with_build_context(tmp_path):
    source = plugin_dir(tmp_path)
    rows = [build_row()]
    locks = [lock_row(digest(source / "template.whl"))]
    document = dependency_descriptor(rows)
    archive = manual_archive(
        tmp_path / "deps.zip",
        document,
        locks,
        {
            "scripts/build.py": SUCCESS_SCRIPT,
            "template.whl": (source / "template.whl").read_bytes(),
        },
    )
    store = PackageStore(tmp_path / "data")
    infos = []

    with store.prepare_zip(archive) as prepared:

        # 记录确认信息并批准构建。
        def confirm(info):
            infos.append(info)
            return True

        result = prepare_dependencies(
            prepared,
            (TAG,),
            lambda: [],
            build_context={
                "python_executable": sys.executable,
                "workspace_parent": tmp_path / "work",
                "confirm": confirm,
            },
        )
        assert result["status"] == "installed"
        assert result["tag"] == TAG
        assert result["used"] == ["built"]
        assert infos[0]["plugin_dir"] == prepared.package_dir.name
        assert infos[0]["script"] == "scripts/build.py"
        assert infos[0]["output"] == OUTPUT
        spec = store.commit(prepared)
    payload = Path(spec["package_dir"]) / "payloads" / TAG
    assert (payload / "site-packages/demo/__init__.py").read_text(
        "utf-8"
    ) == "VALUE = 1\n"
    assert (tmp_path / "work").is_dir()
    assert list((tmp_path / "work").iterdir()) == []


# 已声明构建但未提供上下文时保持 build_required。
def test_missing_wheel_without_context_still_build_required(tmp_path):
    source = plugin_dir(tmp_path)
    archive = manual_archive(
        tmp_path / "deps.zip",
        dependency_descriptor([build_row()]),
        [lock_row(digest(source / "template.whl"))],
        {"scripts/build.py": SUCCESS_SCRIPT},
    )
    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(archive) as prepared:
        with pytest.raises(DependencyError) as error:
            prepare_dependencies(prepared, (TAG,), lambda: [])
        assert error.value.reason == "build_required"
        assert error.value.message == TAG
        assert not (prepared.package_dir / "payloads").exists()


# 拒绝确认时 build_required 原样上抛且不留下 payload。
def test_prepare_dependencies_rejects_unconfirmed_build(tmp_path):
    source = plugin_dir(tmp_path)
    archive = manual_archive(
        tmp_path / "deps.zip",
        dependency_descriptor([build_row()]),
        [lock_row(digest(source / "template.whl"))],
        {"scripts/build.py": SUCCESS_SCRIPT},
    )
    store = PackageStore(tmp_path / "data")
    with store.prepare_zip(archive) as prepared:
        with pytest.raises(DependencyError) as error:
            prepare_dependencies(
                prepared,
                (TAG,),
                lambda: [],
                build_context={
                    "python_executable": sys.executable,
                    "workspace_parent": tmp_path / "work",
                    "confirm": lambda info: False,
                },
            )
        assert error.value.reason == "build_required"
        assert error.value.message == "not_confirmed"
        assert not (prepared.package_dir / "payloads").exists()


# 脚本非零退出时报告退出码与 stderr 末尾。
def test_build_script_failure_reports_exit(tmp_path):
    body = 'import sys\nsys.stderr.write("boom detail")\nsys.exit(3)\n'
    plugin = plugin_dir(tmp_path, body)
    with pytest.raises(DependencyError) as error:
        run_build(plugin, tmp_path)
    assert error.value.reason == "build_required"
    assert error.value.message.startswith("exit 3:")
    assert "boom detail" in error.value.message
    assert list((tmp_path / "work").iterdir()) == []


# 超时后结束整个进程并清理工作区。
def test_build_timeout_kills_process(tmp_path):
    plugin = plugin_dir(tmp_path, PRELUDE + "\ntime.sleep(30)\n")
    spawned = []

    # 记录真实启动的进程以便断言已退出。
    def spawn(argv, env, cwd=None):
        process = process_tree.spawn_worker(argv, env, cwd)
        spawned.append(process)
        return process

    started = time.monotonic()
    with pytest.raises(DependencyError) as error:
        run_build(
            plugin,
            tmp_path,
            build_row=build_row(timeout_seconds=1),
            spawn=spawn,
        )
    assert error.value.reason == "build_required"
    assert error.value.message == "timeout"
    assert time.monotonic() - started < 20
    assert spawned and spawned[0].poll() is not None
    assert list((tmp_path / "work").iterdir()) == []


# 取消请求在停止进程后以 cancelled 结束。
def test_build_cancelled_kills_process(tmp_path):
    plugin = plugin_dir(tmp_path, PRELUDE + "\ntime.sleep(30)\n")
    spawned = []

    # 记录真实启动的进程。
    def spawn(argv, env, cwd=None):
        process = process_tree.spawn_worker(argv, env, cwd)
        spawned.append(process)
        return process

    with pytest.raises(DependencyError) as error:
        run_build(
            plugin,
            tmp_path,
            spawn=spawn,
            cancelled=lambda: bool(spawned),
        )
    assert error.value.reason == "cancelled"
    assert spawned and spawned[0].poll() is not None
    assert list((tmp_path / "work").iterdir()) == []


# 输出目录出现多余文件视为失败。
def test_build_rejects_extra_output(tmp_path):
    body = SUCCESS_SCRIPT + (
        '\n(Path(option("--output-dir")) / "extra.txt").write_text("x")\n'
    )
    plugin = plugin_dir(tmp_path, body)
    with pytest.raises(DependencyError) as error:
        run_build(plugin, tmp_path)
    assert error.value.reason == "build_required"
    assert error.value.message == "unexpected output"


# 输出文件名与声明不符视为失败。
def test_build_rejects_wrong_output_name(tmp_path):
    body = PRELUDE + (
        '\nshutil.copyfile(source(), Path(option("--output-dir"))'
        ' / "other-1.0-py3-none-any.whl")\n'
    )
    plugin = plugin_dir(tmp_path, body)
    with pytest.raises(DependencyError) as error:
        run_build(plugin, tmp_path)
    assert error.value.reason == "build_required"
    assert error.value.message == "unexpected output"


# 产物哈希与锁不一致时拒绝交付。
def test_build_rejects_hash_mismatch(tmp_path):
    plugin = plugin_dir(tmp_path)
    with pytest.raises(DependencyError) as error:
        run_build(plugin, tmp_path, lock_row=lock_row("0" * 64))
    assert error.value.reason == "hash_mismatch"
    assert not (tmp_path / "deliver").exists()


# 产物声明摘要与锁摘要都必须一致。
def test_build_rejects_output_sha_mismatch(tmp_path):
    plugin = plugin_dir(tmp_path)
    with pytest.raises(DependencyError) as error:
        run_build(
            plugin,
            tmp_path,
            build_row=build_row(output_sha256="0" * 64),
        )
    assert error.value.reason == "hash_mismatch"


# 路径穿越的 zip 产物在交付前被拒绝。
def test_build_rejects_unsafe_wheel(tmp_path):
    body = PRELUDE + (
        "\nwith zipfile.ZipFile(\n"
        '    Path(option("--output-dir")) / option("--wheel"), "w"\n'
        ") as archive:\n"
        '    archive.writestr("../evil.py", "x")\n'
    )
    plugin = plugin_dir(tmp_path, body)
    with pytest.raises(DependencyError) as error:
        run_build(plugin, tmp_path, lock_row=lock_row("0" * 64))
    assert error.value.reason == "wheel_unsafe"


# 构建环境只暴露白名单变量，敏感宿主变量不泄漏。
def test_build_environment_blocks_sensitive_variables(tmp_path, monkeypatch):
    names = (
        "OHMYMEME_TEST_SECRET",
        "OHMYMEME_TEST_TOKEN",
        "PIP_INDEX_URL",
        "PIP_NO_INDEX",
        "PYTHONPATH",
        "PYTHONHOME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
    )
    for name in names:
        monkeypatch.setenv(name, "secret-" + name)
    body = PRELUDE + (
        "\nSENSITIVE = (\n" + "".join(f'    "{name}",\n' for name in names) + ")\n"
        "leaked = [name for name in SENSITIVE if name in os.environ]\n"
        "if leaked:\n"
        '    sys.stderr.write("leaked:" + ",".join(leaked))\n'
        "    sys.exit(7)\n"
        "copy_output()\n"
    )
    plugin = plugin_dir(tmp_path, body)
    result = run_build(plugin, tmp_path)
    assert result.is_file()


# 指向包内脚本的符号链接被拒绝；无法创建链接时跳过。
def test_build_rejects_symlink_script(tmp_path):
    plugin = plugin_dir(tmp_path)
    real = write_script(plugin, SUCCESS_SCRIPT, "scripts/real.py")
    link = plugin / "scripts/build.py"
    link.unlink()
    try:
        os.symlink(real, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted")
    calls = []

    # 拒绝发生在启动进程之前。
    def spawn(argv, env, cwd=None):
        calls.append(argv)
        raise AssertionError("spawn must not run")

    with pytest.raises(DependencyError) as error:
        run_build(plugin, tmp_path, spawn=spawn)
    assert error.value.reason == "build_required"
    assert error.value.message == "invalid_script"
    assert calls == []


# 锁行文件名与构建输出不一致时按 lock_invalid 拒绝。
def test_build_rejects_lock_filename_mismatch(tmp_path):
    plugin = plugin_dir(tmp_path)
    with pytest.raises(DependencyError) as error:
        run_build(
            plugin,
            tmp_path,
            lock_row=lock_row(digest(plugin / "template.whl"), "other.whl"),
        )
    assert error.value.reason == "lock_invalid"
