import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from ohmymeme.adapters.plugins import package_store
from ohmymeme.adapters.plugins.package_store import PackageStore


# 加载独立打包工具，不运行 CLI 或任何插件。
@pytest.fixture
def packer():
    path = Path(__file__).resolve().parents[2] / "plugins/tools/payload/package.py"
    spec = importlib.util.spec_from_file_location("extension_packer_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# 写入明确的本地 fixture 资源。
def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, "utf-8")


# 修改 JSON fixture 不启动应用服务。
def save(path, value):
    write(path, json.dumps(value, ensure_ascii=False))


# 封存 fixture 的实际文件摘要，测试不伪造发布许可或 wheel 来源。
def seal(payload):
    files = {
        path.relative_to(payload)
        .as_posix(): hashlib.sha256(path.read_bytes())
        .hexdigest()
        for path in payload.rglob("*")
        if path.is_file() and path.name != "inventory.json"
    }
    save(
        payload / "inventory.json",
        {
            "schema_version": 1,
            "files": files,
            "provenance": {
                "kind": "local-installed-inventory",
                "release_verified": False,
                "note": "Synthetic unit fixture; not a wheel/release artifact",
            },
        },
    )


# 未知插件 ID、外置 payload、多个 schema 和 src 深层 UI 都不依赖官方列表。
@pytest.fixture
def inputs(tmp_path):
    plugin = tmp_path / "plugin"
    payload = tmp_path / "materialized"
    ui = "src/arbitrary_extension/ui"
    document = {
        "schema_version": 3,
        "id": "vendor.unforeseen",
        "version": "1.2.3+unit",
        "display_name": "任意扩展",
        "engines": {"host_api": ">=3,<4"},
        "permissions": {},
        "runtime": {
            "entry_point": {
                "group": "ohmymeme.plugins.v3",
                "name": "vendor.unforeseen",
                "value": "arbitrary_extension:create_plugin",
            },
            "payloads": [
                {"tag": "py3-none-any", "root": "payloads/portable"},
                {"tag": "cp312-cp312-win_amd64", "root": "payloads/windows"},
            ],
        },
        "settings": {"version": 7, "schema": "schemas/settings.json"},
        "actions": [
            {
                "id": "inspect",
                "execution": "request",
                "uses": [],
                "input_schema": "schemas/input.json",
                "result_schema": "schemas/result.json",
            }
        ],
        "services": [
            {
                "id": "store",
                "protocol": "object-store",
                "version": 1,
                "open_schema": "schemas/open.json",
                "uses": [],
            }
        ],
        "contributes": [
            {
                "id": "configure",
                "point": "settings.section",
                "label": "设置",
                "view": {
                    "kind": "iframe",
                    "entry": ui + "/pages/index.html",
                    "assets_root": ui,
                },
                "actions": ["inspect"],
                "icon": "icons/plugin.svg",
            }
        ],
        "resources": [{"id": "parameters", "path": "resources/config.json"}],
        "migrations": [],
    }
    save(plugin / "plugin.json", document)
    for name in ("settings", "input", "result", "open"):
        save(plugin / f"schemas/{name}.json", {"type": "object", "properties": {}})
    save(plugin / "resources/config.json", {"fixture": True})
    write(
        plugin / (ui + "/pages/index.html"),
        '<script src="../assets/controller.js"></script>',
    )
    write(plugin / (ui + "/assets/controller.js"), "/* static unit asset */")
    write(plugin / (ui + "/style.css"), "body { color: red }")
    write(plugin / (ui + "/.venv/private.js"), "must not scan or package")
    write(plugin / (ui + "/algorithm.py"), "must not copy source a second time")
    write(plugin / "icons/plugin.svg", "<svg/>")
    write(plugin / "README.md", "# Fixture extension")
    write(plugin / "LICENSE", "Synthetic unit license; not publication evidence")
    write(plugin / "tests/test_source.py", "must not copy tests")
    write(plugin / "pyproject.toml", "# must not copy repository metadata")
    write(
        plugin / "src/arbitrary_extension/__init__.py",
        "raise AssertionError('source import')",
    )
    write(
        payload / "site-packages/arbitrary_extension/__init__.py",
        "raise AssertionError('payload import')",
    )
    write(payload / "site-packages/synthetic_dependency/__init__.py", "dependency")
    save(payload / "runtime.env.json", {"schema_version": 1, "dll_dirs": []})
    save(
        payload / "dependencies.lock",
        {
            "schema_version": 1,
            "target_tag": "py3-none-any",
            "note": "Synthetic unit fixture only",
        },
    )
    seal(payload)
    return plugin, payload, document, tmp_path / "out"


@pytest.fixture
def managed_inputs(inputs):
    plugin, payload, descriptor, out = inputs
    wheel = "python/wheels/synthetic-1.0-py3-none-any.whl"
    descriptor["runtime"].pop("payloads")
    descriptor["runtime"]["environment"] = {
        "code_root": "python", "requirements": ["./" + wheel],
    }
    save(plugin / "plugin.json", descriptor)
    write(plugin / "python/arbitrary_extension/__init__.py", "raise AssertionError()")
    write(plugin / "python/arbitrary_extension/data.txt", "package data")
    write(plugin / "python/__pycache__/private.pyc", "development cache")
    write(plugin / wheel, "placeholder wheel bytes for static packaging test")
    return plugin, payload, descriptor, out, wheel


def test_managed_archive_matches_host_package_preflight(
    packer, managed_inputs, tmp_path
):
    plugin, _, descriptor, out, wheel = managed_inputs
    report = packer.pack_extension(plugin, None, "py3-none-any", out)
    assert report == packer.pack_extension(plugin, None, "py3-none-any", out)
    assert report["source_provenance"] == {"kind": "managed-environment-source"}
    assert report["lock_sha256"] is None and report["release_verified"] is False
    store = PackageStore(tmp_path / "unused-data")
    with store.prepare_zip(report["path"]) as prepared:
        assert prepared.raw_descriptor == descriptor
        root = prepared.package_dir
        assert (root / wheel).is_file()
        assert (root / "python/arbitrary_extension/data.txt").is_file()
        assert (root / "schemas/settings.json").is_file()
        assert not (root / "python/__pycache__").exists()
        assert not (root / "tests").exists()


def test_managed_package_cli_only_needs_packaging_modules(managed_inputs, tmp_path):
    plugin, _, _, out, wheel = managed_inputs
    original = Path(__file__).resolve().parents[2] / "plugins/tools"
    tools = tmp_path / "independent tools"
    (tools / "payload").mkdir(parents=True)
    for name in ("build.py", "payload/package.py"):
        shutil.copyfile(original / name, tools / name)
    result = subprocess.run(
        [
            sys.executable, "-I", str(tools / "build.py"), "package",
            "--plugin-root", str(plugin), "--target", "py3-none-any", "--out", str(out),
        ],
        cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    with zipfile.ZipFile(report["path"]) as archive:
        assert wheel in archive.namelist()


@pytest.mark.parametrize(
    "metadata, contents",
    [
        ("pyproject.toml", "[project]\nname='local-dependency'\nversion='1.0'\n"),
        (
            "setup.py",
            "from setuptools import setup\n"
            "setup(name='local-dependency', version='1.0')\n",
        ),
    ],
)
def test_managed_directory_dependency_has_packaged_metadata(
    packer, managed_inputs, metadata, contents
):
    plugin, _, descriptor, out, wheel = managed_inputs
    name = "python/local-dependency"
    descriptor["runtime"]["environment"]["requirements"].append("./" + name)
    save(plugin / "plugin.json", descriptor)
    write(plugin / name / "README.md", "Local dependency")
    entry = plugin / name / metadata
    write(entry, contents)
    report = packer.pack_extension(plugin, None, "py3-none-any", out)
    with zipfile.ZipFile(report["path"]) as archive:
        assert {wheel, f"{name}/{metadata}", f"{name}/README.md"} <= set(
            archive.namelist()
        )

    entry.unlink()
    assert (plugin / name / "README.md").is_file()
    invalid_out = out / "invalid"
    with pytest.raises(
        packer.PackagingError, match=f"local dependency missing build metadata: {name}"
    ):
        packer.pack_extension(plugin, None, "py3-none-any", invalid_out)
    assert not invalid_out.exists()


@pytest.mark.parametrize("invalid", ["payload", "target", "wheel", "entry", "outside"])
def test_managed_archive_rejects_missing_or_conflicting_input(
    packer, managed_inputs, invalid
):
    plugin, payload, descriptor, out, _ = managed_inputs
    target = "py3-none-any"
    error = "environment mode does not take --payload-root"
    if invalid != "payload":
        payload = None
    if invalid == "target":
        target = "invalid"
        error = "invalid environment target tag"
    if invalid == "wheel":
        write(plugin / "outside-code/extra.whl", "file omitted from archive")
        descriptor["runtime"]["environment"]["requirements"] = [
            "./outside-code/extra.whl"
        ]
        save(plugin / "plugin.json", descriptor)
        error = "local dependency omitted from archive"
    if invalid == "entry":
        (plugin / "python/arbitrary_extension/__init__.py").unlink()
        error = "plugin entry module missing"
    if invalid == "outside":
        descriptor["runtime"]["environment"]["requirements"] = ["../unbundled.whl"]
        save(plugin / "plugin.json", descriptor)
        error = "local dependency escapes plugin"
    with pytest.raises(packer.PackagingError, match=error):
        packer.pack_extension(plugin, payload, target, out)
    assert not out.exists()


@pytest.mark.parametrize(
    "html",
    [
        "<script>run()</script>",
        "<button onclick='run()'>Run</button>",
        "<p style='display:none'>Hidden</p>",
    ],
)
def test_pack_rejects_ui_incompatible_with_host_csp(packer, inputs, html):
    # 构建期执行同一静态约束，不生成安装后才失效的 UI 包。
    plugin, payload, document, out = inputs
    entry = document["contributes"][0]["view"]["entry"]
    write(plugin / entry, html)
    with pytest.raises(ValueError, match="ui_inline_"):
        packer.pack_extension(plugin, payload, "py3-none-any", out)
    assert not list(out.glob("*.zip"))


# ZIP 通过真实 prepare 解析但从不 commit/安装；路径和 raw schema 引用保持不变。
def test_unknown_extension_prepare_preserves_assets(
    packer, inputs, tmp_path, monkeypatch
):
    plugin, payload, original, out = inputs
    forbidden = Mock(side_effect=AssertionError("no install, subprocess or pip"))
    monkeypatch.setattr(PackageStore, "commit", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    report = packer.pack_extension(plugin, payload, "py3-none-any", out)
    assert report["report_tag"] == "prototype-package"
    assert report["release_verified"] is False
    assert report["license_approved"] is False
    assert report["source_provenance"]["kind"] == "local-installed-inventory"
    store = PackageStore(tmp_path / "unused-data")
    with store.prepare_zip(report["path"]) as prepared:
        root = prepared.package_dir
        raw = prepared.raw_descriptor
        assert raw["id"] == "vendor.unforeseen"
        assert raw["settings"] == original["settings"]
        assert raw["actions"] == original["actions"]
        assert raw["services"] == original["services"]
        assert raw["contributes"] == original["contributes"]
        assert raw["runtime"]["payloads"] == [
            {
                **original["runtime"]["payloads"][0],
                "lock_sha256": packer.digest(payload / "dependencies.lock"),
            }
        ]
        assert prepared.descriptor["settings"]["schema"]["type"] == "object"
        for name in (
            "schemas/input.json",
            "schemas/result.json",
            "schemas/open.json",
            "schemas/settings.json",
            "resources/config.json",
            "icons/plugin.svg",
            "src/arbitrary_extension/ui/pages/index.html",
            "src/arbitrary_extension/ui/assets/controller.js",
            "README.md",
            "LICENSE",
        ):
            assert (root / name).read_bytes() == (plugin / name).read_bytes()
        module = "payloads/portable/site-packages/arbitrary_extension/__init__.py"
        assert (root / module).is_file()
        assert (
            root / "payloads/portable/site-packages/synthetic_dependency/__init__.py"
        ).is_file()
        packaged_payload = root / "payloads/portable"
        inventory = json.loads((packaged_payload / "inventory.json").read_text("utf-8"))
        assert inventory["files"]
        for name, expected in inventory["files"].items():
            assert packer.digest(packaged_payload / name) == expected
        assert not (root / "src/arbitrary_extension/__init__.py").exists()
        assert not (root / "src/arbitrary_extension/ui/.venv").exists()
        assert not (root / "src/arbitrary_extension/ui/algorithm.py").exists()
        assert not (root / "tests").exists()
        assert not (root / "pyproject.toml").exists()
        assert not (root / "payloads/windows").exists()
        assert (
            json.loads((root / "package-report.json").read_text("utf-8"))[
                "release_verified"
            ]
            is False
        )
    assert not root.exists()
    assert not store.root.exists()
    assert "arbitrary_extension" not in sys.modules
    assert json.loads((plugin / "plugin.json").read_text("utf-8")) == original
    forbidden.assert_not_called()


# 描述符已有 lock 摘要时必须匹配，并保留所有非 payload 的原字段。
def test_declared_lock_digest_matches(packer, inputs):
    plugin, payload, document, out = inputs
    document["runtime"]["payloads"][0]["lock_sha256"] = packer.digest(
        payload / "dependencies.lock"
    )
    save(plugin / "plugin.json", document)
    report = packer.pack_extension(plugin, payload, "py3-none-any", out)
    assert report["lock_sha256"] == document["runtime"]["payloads"][0]["lock_sha256"]


def test_sdk3_install_time_dependencies_rejected(packer, inputs):
    plugin, payload, document, out = inputs
    document["runtime"]["dependencies"] = {"lock": "dependencies.lock"}
    save(plugin / "plugin.json", document)
    with pytest.raises(packer.PackagingError, match="payload_build_required"):
        packer.pack_extension(plugin, payload, "py3-none-any", out)
    assert not out.exists()
    assert not hasattr(packer, "pack_dependency_extension")


def test_cli_rejects_removed_dependency_mode(inputs, monkeypatch):
    plugin, payload, _document, out = inputs
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[2] / "plugins/tools")
    )
    from build import main

    with pytest.raises(SystemExit) as error:
        main(
            [
                "package",
                "--plugin-root",
                str(plugin),
                "--payload-root",
                str(payload),
                "--target",
                "py3-none-any",
                "--out",
                str(out),
                "--dependencies",
            ]
        )
    assert error.value.code == 2
    assert not out.exists()


@pytest.mark.parametrize(
    "failure",
    [
        "payload_missing",
        "inventory_missing",
        "extra_file",
        "missing_file",
        "digest",
        "lock",
        "environment",
        "entry_module",
        "schema",
        "resource",
        "icon",
        "ui",
        "unknown_target",
        "unsafe_payload_root",
        "unsafe_resource",
        "ambiguous_ui",
        "invalid_schema",
        "resource_digest",
        "schema_version",
        "case_collision",
        "lock_target",
    ],
)
# 缺 payload/哈希/声明资源/schema/平台均不生成 source-only 包。
def test_extension_packaging_rejects_incomplete_inputs(packer, inputs, failure):
    plugin, payload, document, out = inputs
    target = "py3-none-any"
    if failure == "payload_missing":
        payload = payload / "absent"
    elif failure == "inventory_missing":
        (payload / "inventory.json").unlink()
    elif failure == "extra_file":
        write(payload / "unexpected.py", "extra")
    elif failure == "missing_file":
        (payload / "runtime.env.json").unlink()
    elif failure == "digest":
        write(payload / "site-packages/arbitrary_extension/__init__.py", "changed")
    elif failure == "lock":
        document["runtime"]["payloads"][0]["lock_sha256"] = "0" * 64
    elif failure == "environment":
        save(
            payload / "runtime.env.json", {"schema_version": 1, "env": {"PATH": "host"}}
        )
        seal(payload)
    elif failure == "entry_module":
        (payload / "site-packages/arbitrary_extension/__init__.py").unlink()
        seal(payload)
    elif failure == "schema":
        (plugin / "schemas/input.json").unlink()
    elif failure in ("resource", "resource_digest"):
        if failure == "resource":
            (plugin / "resources/config.json").unlink()
        else:
            document["resources"][0]["sha256"] = "0" * 64
    elif failure == "icon":
        (plugin / "icons/plugin.svg").unlink()
    elif failure == "ui":
        (plugin / "src/arbitrary_extension/ui/pages/index.html").unlink()
    elif failure == "unknown_target":
        target = "cp999-cp999-unknown"
    elif failure == "unsafe_payload_root":
        document["runtime"]["payloads"][0]["root"] = "../host"
    elif failure == "unsafe_resource":
        document["resources"][0]["path"] = "../host"
    elif failure == "ambiguous_ui":
        document["contributes"][0]["view"]["entry"] = "index.html"
        write(plugin / "index.html", "<p>ambiguous repository root</p>")
    elif failure == "invalid_schema":
        save(plugin / "schemas/input.json", {"type": "not-a-JSON-type"})
    elif failure == "schema_version":
        document["schema_version"] = 1
    elif failure == "case_collision":
        document["resources"].append({"id": "case", "path": "README.MD"})
    elif failure == "lock_target":
        save(payload / "dependencies.lock", {"target_tag": "cp312-cp312-win_amd64"})
        seal(payload)
    save(plugin / "plugin.json", document)
    with pytest.raises(packer.PackagingError, match="payload_build_required"):
        packer.pack_extension(plugin, payload, target, out)
    assert not out.exists() or not list(out.glob("*.zip"))


# 没有锁的明确本机库存只能产生 prototype 报告，不能补造锁摘要。
def test_unlocked_local_inventory_remains_prototype(packer, inputs):
    plugin, payload, _document, out = inputs
    (payload / "dependencies.lock").unlink()
    seal(payload)
    result = packer.pack_extension(plugin, payload, "py3-none-any", out)
    assert result["release_verified"] is False
    assert result["lock_sha256"] is None
    with zipfile.ZipFile(result["path"]) as archive:
        raw = json.loads(archive.read("plugin.json"))
    assert "lock_sha256" not in raw["runtime"]["payloads"][0]


# 同输入可复用相同字节产物，已有不同 ZIP 不覆盖且不残留临时文件。
def test_extension_package_determinism_and_no_overwrite(packer, inputs):
    plugin, payload, _document, out = inputs
    first = packer.pack_extension(plugin, payload, "py3-none-any", out)
    second = packer.pack_extension(plugin, payload, "py3-none-any", out)
    assert second["sha256"] == first["sha256"]
    archive = Path(first["path"])
    original = archive.read_bytes()
    write(plugin / "README.md", "different package")
    with pytest.raises(packer.PackagingError, match="different archive"):
        packer.pack_extension(plugin, payload, "py3-none-any", out)
    assert archive.read_bytes() == original
    assert not list(out.glob(".extension-*"))
    assert not list(out.glob("*.lock"))


@pytest.mark.parametrize("limit", ["MAX_FILE_BYTES", "MAX_TOTAL_BYTES", "MAX_MEMBERS"])
# 降低配额只测边界，不生成巨型 fixture 或执行真实安装。
def test_extension_package_quotas(packer, inputs, monkeypatch, limit):
    plugin, payload, _document, out = inputs
    monkeypatch.setattr(packer, limit, 1)
    with pytest.raises(packer.PackagingError, match="quota"):
        packer.pack_extension(plugin, payload, "py3-none-any", out)
    assert not out.exists()


# 同步消费者的成员/总量配额，避免离线打出的 ZIP 无法进入 prepare。
def test_extension_package_limits_match_prepare(packer):
    assert packer.MAX_FILE_BYTES == package_store.MAX_FILE_BYTES
    assert packer.MAX_TOTAL_BYTES == package_store.MAX_TOTAL_BYTES
    assert packer.MAX_MEMBERS == package_store.MAX_MEMBERS


# 库存通过后被更改的模块不能用第二次重新计算摘要洗成可打包内容。
def test_payload_mutation_after_validation_rejected(packer, inputs, monkeypatch):
    plugin, payload, _document, out = inputs
    original = packer.plan_members

    # 在库存验证与打包计划之间模拟输入被修改。
    def changed(files, directories, pinned):
        write(payload / "site-packages/arbitrary_extension/__init__.py", "changed")
        return original(files, directories, pinned)

    monkeypatch.setattr(packer, "plan_members", changed)
    with pytest.raises(packer.PackagingError, match="changed after validation"):
        packer.pack_extension(plugin, payload, "py3-none-any", out)
    assert not out.exists()


# CLI 输出原型标签及真实 ZIP 摘要，不调用安装器 commit。
def test_extension_package_cli(packer, inputs, capsys, monkeypatch):
    plugin, payload, _document, out = inputs
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[2] / "plugins/tools")
    )
    from build import main

    main(
        [
            "package",
            "--plugin-root",
            str(plugin),
            "--payload-root",
            str(payload),
            "--target",
            "py3-none-any",
            "--out",
            str(out),
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert report["report_tag"] == "prototype-package"
    assert report["release_verified"] is False
    assert Path(report["path"]).is_file()
