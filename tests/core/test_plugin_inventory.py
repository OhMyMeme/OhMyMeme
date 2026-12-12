import builtins
import hashlib
import importlib.util
import json
import sys
import tomllib
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[2]


# 只加载本次独立脚本，不触发宿主、插件入口或环境创建。
@pytest.fixture
def modules():
    result = []
    for name in ("inventory", "checks"):
        spec = importlib.util.spec_from_file_location(
            name, ROOT / "plugins" / "tools" / (name + ".py")
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        result.append(module)
    return result


# 合成任意命名的 SDK3 包，factory 故意不可导入。
def plugin(repository, folder="unknown-folder", identity="vendor.unforeseen", qa=True):
    root = repository / "plugins" / folder
    root.mkdir(parents=True)
    document = {
        "schema_version": 3,
        "id": identity,
        "version": "1.2.3",
        "display_name": "Unknown extension",
        "engines": {"host_api": ">=3,<4"},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
                "name": identity,
                "value": "never_import_me:create_plugin",
            },
            "payloads": [{"tag": "py3-none-any", "root": "payloads/portable"}],
        },
        "settings": {"version": 1, "schema": {"type": "object"}},
        "actions": [],
    }
    save(root / "plugin.json", document)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "arbitrary-project"\nversion = "1.2.3"\n'
        '[project.entry-points."ohmymeme.plugins.v3"]\n'
        + json.dumps(identity)
        + ' = "never_import_me:create_plugin"\n'
        + ('[project.optional-dependencies]\nqa = ["pytest>=9"]\n' if qa else ""),
        encoding="utf-8",
    )
    (root / "never_import_me.py").write_text('raise AssertionError("factory imported")')
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_local.py").write_text('raise AssertionError("test executed")')
    (tests / "test_ui.cjs").write_text('throw new Error("test executed")')
    return root


# 修改 JSON 仅用于单元合成输入，不制造发布产物。
def save(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def test_inventory_unknown_identity_and_no_imports(tmp_path, modules, monkeypatch):
    reader, _ = modules
    plugin(tmp_path)
    real_import = builtins.__import__

    def guarded(name, *args, **kwargs):
        assert not name.startswith(("never_import_me", "ohmymeme."))
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    assert reader.inventory(tmp_path) == {
        "include": [
            {
                "id": "vendor.unforeseen",
                "path": "plugins/unknown-folder",
                "project": "arbitrary-project",
                "api_version": 3,
                "tests": {
                    "python": "plugins/unknown-folder/tests",
                    "node": ["plugins/unknown-folder/tests/test_ui.cjs"],
                },
            }
        ]
    }


@pytest.mark.parametrize("missing", ["plugin.json", "pyproject.toml"])
def test_missing_metadata_refused(tmp_path, modules, missing):
    reader, _ = modules
    root = plugin(tmp_path)
    (root / missing).unlink()
    with pytest.raises(reader.InventoryError, match="plugin_metadata_missing"):
        reader.inventory(tmp_path)


@pytest.mark.parametrize("version", [1, 2, "2"])
def test_unknown_schema_refused(tmp_path, modules, version):
    reader, _ = modules
    root = plugin(tmp_path)
    document = json.loads((root / "plugin.json").read_text())
    document["schema_version"] = version
    save(root / "plugin.json", document)
    with pytest.raises(reader.InventoryError, match="plugin_metadata_invalid"):
        reader.inventory(tmp_path)


def test_duplicate_identity_not_preferred_by_folder(tmp_path, modules):
    reader, _ = modules
    plugin(tmp_path, "first")
    plugin(tmp_path, "second")
    with pytest.raises(reader.InventoryError, match="duplicate_plugin_id"):
        reader.inventory(tmp_path)


def test_project_metadata_mismatch_refused(tmp_path, modules):
    reader, _ = modules
    root = plugin(tmp_path)
    path = root / "pyproject.toml"
    path.write_text(path.read_text().replace('version = "1.2.3"', 'version = "9.0.0"'))
    with pytest.raises(reader.InventoryError, match="plugin_project_metadata_mismatch"):
        reader.inventory(tmp_path)


def test_empty_inventory_and_cli_json(tmp_path, modules, capsys):
    reader, _ = modules
    (tmp_path / "plugins").mkdir()
    from build import main

    main(["inventory", "--repository", str(tmp_path)])
    assert json.loads(capsys.readouterr().out) == {"include": []}


@pytest.mark.parametrize("windows", [False, True])
def test_qa_commands_isolate_paths_with_spaces_and_no_editables(
    tmp_path, modules, windows
):
    _, checks = modules
    repository = tmp_path / "checkout with spaces"
    root = plugin(repository)
    plan = checks.qa_plan(repository, "vendor.unforeseen", windows=windows)
    commands = plan["commands"]
    assert commands[0][1:4] == ["-I", "-m", "venv"]
    python = commands[1][0]
    assert (
        Path(python)
        .as_posix()
        .endswith("Scripts/python.exe" if windows else "bin/python")
    )
    assert commands[1][-2:] == [
        str(repository / "packages/plugin-sdk"),
        str(root) + "[qa]",
    ]
    assert "--isolated" in commands[1]
    assert all(
        "-e" not in command and "requirements-dev.txt" not in command
        for command in commands
    )
    assert commands[2][0] == python
    assert commands[2][1:4] == ["-I", "-m", "pytest"]
    assert commands[2][-2] == str(root / "tests")
    assert commands[3] == ["node", "--test", str(root / "tests/test_ui.cjs")]
    assert plan["cwd"] == str(root)


def test_qa_multiple_plugins_have_separate_processes_and_venvs(
    tmp_path, modules, monkeypatch
):
    _, checks = modules
    plugin(tmp_path, "first", "vendor.one")
    plugin(tmp_path, "second", "vendor.two")
    plans = [
        checks.qa_plan(tmp_path, identity) for identity in ("vendor.one", "vendor.two")
    ]
    assert plans[0]["environment"] != plans[1]["environment"]
    spawn = Mock()
    monkeypatch.setattr(checks.subprocess, "run", spawn)
    monkeypatch.setenv("PYTHONPATH", "host/src;neighbor/src")
    monkeypatch.setenv("VIRTUAL_ENV", "host-venv")
    for plan in plans:
        checks.run_qa(plan)
    assert spawn.call_count == 8
    for call in spawn.call_args_list:
        assert "PYTHONPATH" not in call.kwargs["env"]
        assert "VIRTUAL_ENV" not in call.kwargs["env"]
        assert call.kwargs["env"]["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
        assert call.kwargs["check"] is True
    assert not (tmp_path / ".plugin-qa").exists()


def test_missing_package_qa_extra_fails_before_install(tmp_path, modules, monkeypatch):
    reader, checks = modules
    plugin(tmp_path, qa=False)
    spawn = Mock()
    monkeypatch.setattr(checks.subprocess, "run", spawn)
    with pytest.raises(reader.InventoryError, match="plugin_qa_metadata_required"):
        checks.qa_plan(tmp_path, "vendor.unforeseen")
    spawn.assert_not_called()


def test_cli_qa_defaults_to_plan_only(tmp_path, modules, monkeypatch, capsys):
    _, checks = modules
    plugin(tmp_path)
    execute = Mock()
    monkeypatch.setattr(checks, "run_qa", execute)
    from build import main

    main(
        ["checks", "--repository", str(tmp_path), "qa", "--plugin", "vendor.unforeseen"]
    )
    execute.assert_not_called()
    assert json.loads(capsys.readouterr().out)["id"] == "vendor.unforeseen"


def test_existing_qa_venv_is_not_reused(tmp_path, modules, monkeypatch):
    reader, checks = modules
    plugin(tmp_path)
    plan = checks.qa_plan(tmp_path, "vendor.unforeseen")
    Path(plan["environment"]).mkdir(parents=True)
    spawn = Mock()
    monkeypatch.setattr(checks.subprocess, "run", spawn)
    with pytest.raises(reader.InventoryError, match="plugin_qa_environment_exists"):
        checks.run_qa(plan)
    spawn.assert_not_called()


def test_missing_staging_refuses_before_pack_or_process(tmp_path, modules, monkeypatch):
    reader, checks = modules
    plugin(tmp_path)
    package = Mock()
    monkeypatch.setattr(checks, "pack", package)
    with pytest.raises(SystemExit) as error:
        from build import main

        main(["checks", "--repository", str(tmp_path), "pack", "--staging-root", ""])
    assert error.value.code == 2
    package.assert_not_called()
    with pytest.raises(reader.InventoryError, match="payload_build_required"):
        checks.package_plan(tmp_path, tmp_path)


def test_pack_plan_consumes_declared_payloads_not_source_factory(
    tmp_path, modules, monkeypatch
):
    _, checks = modules
    root = plugin(tmp_path)
    payload = tmp_path / "staging/vendor.unforeseen/py3-none-any"
    payload.mkdir(parents=True)
    save(payload / "inventory.json", {"unit_mock": True})
    plan = checks.package_plan(tmp_path, tmp_path / "staging")
    assert plan == [
        {
            "plugin_root": str(root),
            "payload_root": str(payload),
            "target_tag": "py3-none-any",
        }
    ]
    packer = Mock(return_value={"release_verified": False})
    from payload import package as package_builder

    monkeypatch.setattr(package_builder, "pack_extension", packer)
    assert checks.pack(plan, "out") == [{"release_verified": False}]
    packer.assert_called_once_with(**plan[0], output_dir="out")
    assert not (tmp_path / "out").exists()


# 使用临时归档模拟 CI 的离线输入，验证提交、平台和项目身份及原子发布。
@pytest.mark.parametrize("failure", ["digest", "revision", "project", "install", None])
def test_locked_staging(tmp_path, modules, monkeypatch, failure):
    _, checks = modules
    from payload import wheels

    plugin(tmp_path)
    sdk = tmp_path / "packages/plugin-sdk"
    sdk.mkdir(parents=True)
    (sdk / "pyproject.toml").write_text('[project]\nversion = "3.0.0"\n')
    tag = "py3-none-any"
    name = f"vendor.unforeseen/{tag}"
    lock = {
        "schema_version": 1,
        "target_tag": tag,
        "sdk_version": "3.0.0",
        "python_version": "3.12.14",
        "plugin": {
            "distribution": "wrong" if failure == "project" else "arbitrary-project",
            "version": "1.2.3",
        },
    }
    archive = tmp_path / "inputs.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("revision", "1" * 40)
        bundle.writestr(name + "/payload.lock.json", json.dumps(lock))
        bundle.writestr(name + "/wheelhouse/demo.whl", b"fixture")
    staging = tmp_path / "staging"
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    args = (
        tmp_path,
        staging,
        None,
        archive,
        "0" * 64 if failure == "digest" else digest,
        "2" * 40 if failure == "revision" else "1" * 40,
    )

    # 替身只产生测试库存，真实合成 wheel 的安装由 payload 单元覆盖。
    def install(path, house, output, root):
        assert json.loads(path.read_text()) == lock
        assert (house / "demo.whl").read_bytes() == b"fixture"
        assert root == "payloads/portable"
        output.mkdir(parents=True)
        save(output / "inventory.json", {})
        if failure == "install":
            raise ValueError("synthetic install failure")

    build = Mock(side_effect=install)
    monkeypatch.setattr(wheels, "build_payload", build)
    if failure:
        with pytest.raises(ValueError, match="mismatch|synthetic install failure"):
            checks.prepare_staging(*args)
        assert not staging.exists()
        assert build.call_count == int(failure == "install")
    else:
        checks.prepare_staging(*args)
        assert checks.package_plan(tmp_path, staging)[0]["payload_root"] == str(
            staging / name
        )
        with pytest.raises(ValueError, match="staging must be new"):
            checks.prepare_staging(*args)


def test_workflows_separate_jobs_and_require_real_payload_staging():
    # 单元只检查实际接线文本；插件门禁与宿主流程分属不同工作流。
    plugins = (ROOT / ".github/workflows/plugins.yml").read_text("utf-8")
    assert "matrix: ${{ fromJSON(" in plugins
    assert "needs: plugin-inventory" in plugins
    assert 'checks qa --plugin "$PLUGIN_ID" --execute' in plugins
    assert "--staging-root" in plugins
    assert "PLUGIN_PAYLOAD_STAGING" in plugins
    assert "if-no-files-found: error" in plugins
    for name in ("build.yml", "check.yml", "nightly.yml"):
        text = (ROOT / ".github/workflows" / name).read_text("utf-8")
        assert "jobs:" in text
        assert "plugins/" not in text
        assert "plugin_checks" not in text
        assert "PLUGIN_PAYLOAD_STAGING" not in text
    mise = tomllib.loads((ROOT / "mise.toml").read_text("utf-8"))
    assert (
        mise["tasks"]["test-python"]["run"] == "uv run --locked python -m pytest tests/"
    )
    assert not any(name.startswith("plugins-") for name in mise["tasks"])
    assert "plugin_packaging.py" not in (ROOT / "mise.toml").read_text("utf-8")
    plugin_mise = tomllib.loads((ROOT / "plugins/mise.toml").read_text("utf-8"))
    assert set(plugin_mise["tasks"]) == {
        "plugins-pack",
        "plugins-inventory",
        "plugins-test",
    }
    for row in plugin_mise["tasks"].values():
        assert row["run"].startswith("python plugins/tools/build.py ")
    assert "requirements-test-plugins" not in (ROOT / "pyproject.toml").read_text(
        "utf-8"
    )
