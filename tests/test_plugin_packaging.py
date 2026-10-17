import json
import ast
import os
import shutil
import subprocess
import sys
import sysconfig
import zipfile
from email.parser import Parser
from pathlib import Path
from types import SimpleNamespace

import pytest
from setuptools import build_meta

import scripts.plugin_packaging as packaging
from ohmymeme.core.plugins.runtime import seeding

ROOT = Path(__file__).resolve().parents[1]
PACKAGING_SCRIPT = ROOT / "scripts" / "plugin_packaging.py"
PLUGIN_PATHS = [
    "plugins/source.qqnt",
    "plugins/source.telegram",
    "plugins/source.douyin",
    "plugins/source.wechat",
    "plugins/sync.ftp",
    "plugins/sync.s3",
    "plugins/sync.r2",
    "plugins/sync.webdav",
    "plugins/transport.lan",
]


def _run_source_cli(staging, source_manifest, report):
    # Execute the packaging CLI against the copied fixture, not expected data.
    result = subprocess.run(
        [
            sys.executable,
            str(PACKAGING_SCRIPT),
            "--source",
            "--frozen-staging",
            str(staging),
            "--staging-manifest",
            str(staging / "staging-manifest.json"),
            "--source-manifest",
            str(source_manifest),
            "--frozen-manifest",
            "ohmymeme/config/plugin-manifest.json",
            "--report",
            str(report),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    return result, json.loads(report.read_text(encoding="utf-8"))


def test_stage_metadata_carries_pep639_license_files(tmp_path):
    # Real setuptools metadata must retain every plugin's declared GPL file.
    staging = tmp_path / "staging"
    staging_manifest = staging / "staging-manifest.json"
    result = subprocess.run(
        [
            sys.executable,
            str(PACKAGING_SCRIPT),
            "--stage",
            "--staging-dir",
            str(staging),
            "--staging-manifest",
            str(staging_manifest),
            "--source-manifest",
            str(ROOT / "config/plugin-manifest.json"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout
    manifest = json.loads(staging_manifest.read_text(encoding="utf-8"))
    for row in manifest["packages"]:
        metadata_name = next(
            name for name in row["metadata_files"] if name.endswith("/METADATA")
        )
        metadata = Parser().parsestr((staging / metadata_name).read_text("utf-8"))
        assert metadata.get("License-Expression") == "GPL-3.0-only"
        assert metadata.get_all("License-File") == ["LICENSE"]
        license_name = metadata_name.rsplit("/", 1)[0] + "/licenses/LICENSE"
        assert (staging / license_name).read_bytes() == (
            ROOT / "plugins" / row["id"] / "LICENSE"
        ).read_bytes()


def test_root_metadata_carries_only_owned_pep639_license_file(tmp_path):
    # Host metadata lists only the actual root GPL file, not third-party notices.
    project = tmp_path / "host"
    project.mkdir()
    for name in ("LICENSE", "README.md", "setup.py"):
        shutil.copy2(ROOT / name, project / name)
    shutil.copytree(ROOT / "src/ohmymeme", project / "src/ohmymeme")
    metadata_root = project / "metadata"
    metadata_root.mkdir()
    previous = Path.cwd()
    try:
        os.chdir(project)
        dist_info_name = build_meta.prepare_metadata_for_build_wheel(str(metadata_root))
    finally:
        os.chdir(previous)
    dist_info = metadata_root / dist_info_name
    metadata = Parser().parsestr((dist_info / "METADATA").read_text("utf-8"))

    assert metadata.get("License-Expression") == "GPL-3.0-only"
    assert metadata.get_all("License-File") == ["LICENSE"]
    assert (dist_info / "licenses/LICENSE").read_bytes() == (
        ROOT / "LICENSE"
    ).read_bytes()
    assert sorted(path.name for path in (dist_info / "licenses").iterdir()) == [
        "LICENSE"
    ]


def test_staging_rejects_unclaimed_pep639_license_file(tmp_path):
    # A frozen licenses directory cannot carry a file absent from License-File.
    staging = tmp_path / "unclaimed-license-staging"
    shutil.copytree(ROOT / "fixtures/plugin-parity/frozen-staging", staging)
    extra = staging / "ohmymeme_plugin_qqnt-0.1.0.dist-info/licenses/UNDECLARED-NOTICE"
    extra.write_text("not declared by metadata", encoding="utf-8")
    manifest_path = staging / "staging-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    row = next(item for item in manifest["packages"] if item["id"] == "source.qqnt")
    row["metadata_files"].append(
        "ohmymeme_plugin_qqnt-0.1.0.dist-info/licenses/UNDECLARED-NOTICE"
    )
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    result, report = _run_source_cli(
        staging, ROOT / "config/plugin-manifest.json", tmp_path / "report.json"
    )

    assert result.returncode == 1
    assert report["status"] == "REJECTED"
    assert any("unclaimed staged license" in error for error in report["errors"])


def test_rogue_dist_info_is_rejected(tmp_path):
    # A real staged copy with an extra dist-info must fail closed.
    staging = tmp_path / "rogue-staging"
    shutil.copytree(ROOT / "fixtures/plugin-parity/frozen-staging", staging)
    rogue = staging / "rogue_plugin-9.9.9.dist-info"
    rogue.mkdir()
    (rogue / "METADATA").write_text(
        "Name: rogue-plugin\nVersion: 9.9.9\n", encoding="utf-8"
    )
    result, report = _run_source_cli(
        staging, ROOT / "config/plugin-manifest.json", tmp_path / "report.json"
    )
    assert result.returncode == 1
    assert report["status"] == "REJECTED"
    assert any("unknown or misplaced dist-info" in error for error in report["errors"])


@pytest.mark.parametrize("newline", [b" ", b"\r\n"])
def test_noncanonical_source_manifest_is_rejected(tmp_path, newline):
    # Semantically valid but noncanonical source bytes cannot pass.
    staging = tmp_path / "noncanonical-staging"
    shutil.copytree(ROOT / "fixtures/plugin-parity/frozen-staging", staging)
    source = tmp_path / "source-manifest.json"
    raw = (ROOT / "config/plugin-manifest.json").read_bytes()
    if newline == b" ":
        source.write_bytes(raw + newline)
    else:
        source.write_bytes(raw.replace(b"\n", newline))
    result, report = _run_source_cli(staging, source, tmp_path / "report.json")
    assert result.returncode == 1
    assert report["status"] == "REJECTED"
    assert any(
        "source manifest" in error and "canonical" in error
        for error in report["errors"]
    )


def test_equal_noncanonical_source_and_frozen_are_rejected(tmp_path):
    # Equal malformed projections must not turn byte equality into PASS.
    staging = tmp_path / "equal-noncanonical-staging"
    shutil.copytree(ROOT / "fixtures/plugin-parity/frozen-staging", staging)
    source = tmp_path / "source-manifest.json"
    source.write_bytes((ROOT / "config/plugin-manifest.json").read_bytes() + b" ")
    frozen = staging / "ohmymeme/config/plugin-manifest.json"
    frozen.write_bytes(frozen.read_bytes() + b" ")
    result, report = _run_source_cli(staging, source, tmp_path / "report.json")
    assert result.returncode == 1
    assert report["status"] == "REJECTED"
    assert any("source manifest" in error for error in report["errors"])


def test_bad_staging_is_rejected_before_provider_probe(monkeypatch):
    # The invalid committed fixture must stop before any factory probe call.
    called = []

    def probe(*args):
        called.append(args)
        return [], []

    monkeypatch.setattr(packaging, "_probe_factories", probe)
    args = SimpleNamespace(
        source_manifest="config/plugin-manifest.json",
        frozen_staging="fixtures/plugin-parity/frozen-staging-invalid",
        staging_manifest=(
            "fixtures/plugin-parity/frozen-staging-invalid/staging-manifest.json"
        ),
        frozen_manifest="ohmymeme/config/plugin-manifest.json",
    )
    report = packaging._run_source(args)
    assert report["status"] == "REJECTED"
    assert called == []


def test_stale_staged_module_is_rejected_before_provider_probe(monkeypatch, tmp_path):
    # A stale staged module must fail hash verification before any factory import.
    staging = tmp_path / "stale-staging"
    shutil.copytree(ROOT / "fixtures/plugin-parity/frozen-staging", staging)
    staged_module = staging / "ohmymeme_plugin_sync_webdav/__init__.py"
    staged_module.write_bytes(staged_module.read_bytes() + b"\n# stale staging probe\n")
    called = []

    def probe(*args):
        called.append(args)
        return [], []

    monkeypatch.setattr(packaging, "_probe_factories", probe)
    args = SimpleNamespace(
        source_manifest="config/plugin-manifest.json",
        frozen_staging=str(staging),
        staging_manifest=str(staging / "staging-manifest.json"),
        frozen_manifest="ohmymeme/config/plugin-manifest.json",
    )
    report = packaging._run_source(args)

    assert report["status"] == "REJECTED"
    assert any("hash mismatch for staged" in error for error in report["errors"])
    assert called == []


def test_outside_direct_url_is_rejected_before_provider_probe(monkeypatch):
    # Valid metadata cannot override a direct_url source tree outside this worktree.
    class FakeDistribution:
        def __init__(self, provider_id):
            self.metadata = {"Name": packaging._distribution_name(provider_id)}
            self.version = "0.1.0"
            self.entry_points = (
                SimpleNamespace(
                    group=packaging.ENTRY_POINT_GROUP,
                    name=provider_id,
                    value=f"{packaging._module_name(provider_id)}:create_plugin",
                ),
            )

        def read_text(self, name):
            assert name == "direct_url.json"
            return json.dumps(
                {
                    "url": "file:///C:/outside/todo13-plugin",
                    "dir_info": {"editable": True},
                }
            )

        def locate_file(self, value):
            return ROOT / ".venv/Lib/site-packages"

    def distribution(name):
        provider_id = next(
            provider_id
            for provider_id in packaging._canonical_ids()
            if packaging._distribution_name(provider_id) == name
        )
        return FakeDistribution(provider_id)

    called = []
    monkeypatch.setattr(packaging.importlib_metadata, "distribution", distribution)
    monkeypatch.setattr(packaging, "_run_process", lambda command: "")
    monkeypatch.setattr(
        packaging, "_probe_factories", lambda *args: (called.append(args) or ([], []))
    )
    report = packaging._run_editable(PLUGIN_PATHS)
    assert report["status"] == "REJECTED"
    assert called == []
    assert any("direct_url.url" in error for error in report["errors"])


@pytest.mark.parametrize("module_name", ["scripts.build", "scripts.nuitka.build"])
def test_build_timeout_is_captured_and_rejected(monkeypatch, module_name):
    # The build runner passes a timeout to subprocess.run and rejects a hung child.
    module = __import__(module_name, fromlist=["_"])
    captured = []

    def timeout_stub(command, **kwargs):
        captured.append({"command": command, "timeout": kwargs.get("timeout")})
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(module.subprocess, "run", timeout_stub)
    monkeypatch.setattr(module, "BUILD_TIMEOUT", 0.2)
    with pytest.raises(SystemExit) as error:
        module._run_bounded(["hung-build"])
    assert error.value.code == 124
    assert captured == [{"command": ["hung-build"], "timeout": 0.2}]

    monkeypatch.undo()
    monkeypatch.setattr(module, "BUILD_TIMEOUT", 0.2)
    with pytest.raises(SystemExit) as error:
        module._run_bounded([sys.executable, "-c", "import time; time.sleep(30)"])
    assert error.value.code == 124


def _write_hung_child(path, body):
    path.write_text(
        "import time\n" "from pathlib import Path\n" + body + "time.sleep(30)\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    ("module_name", "build_name", "check_name"),
    [
        ("scripts.build", "build_pyinstaller", "check_pyinstaller"),
        ("scripts.nuitka.build", "build_nuitka", "check_nuitka"),
    ],
)
def test_compiler_timeout_reclaims_owned_outputs_and_preserves_existing(
    monkeypatch, tmp_path, module_name, build_name, check_name
):
    # The compiler stub writes partial output and then hangs; the build wrapper
    # must preserve the original timeout exit while reclaiming only new paths.
    module = __import__(module_name, fromlist=["_"])
    project_root = tmp_path
    build_root = project_root / "build"
    dist_root = project_root / "dist"
    build_root.mkdir()
    dist_root.mkdir()
    (build_root / "existing-output").write_text("keep", encoding="utf-8")
    (dist_root / "existing-output").write_text("keep", encoding="utf-8")
    partial_dist = dist_root / "partial-output"
    partial_build = build_root / "partial-output"
    child = tmp_path / "hung-compiler.py"
    _write_hung_child(
        child,
        "import sys\n"
        "for value in sys.argv[1:]:\n"
        "    output = Path(value)\n"
        "    output.mkdir(parents=True, exist_ok=True)\n"
        "    (output / 'partial.marker').write_text('partial', encoding='utf-8')\n",
    )

    monkeypatch.setattr(module, "PROJECT_ROOT", project_root)
    monkeypatch.setattr(module, "BUILD_DIR", dist_root)
    monkeypatch.setattr(module, "PACKAGE_DIR", tmp_path)
    monkeypatch.setattr(module, "SRC_DIR", tmp_path / "src")
    monkeypatch.setattr(module, "PYTHON", sys.executable)
    monkeypatch.setattr(module, "BUILD_TIMEOUT", 0.2)
    monkeypatch.setattr(module, check_name, lambda: None)
    monkeypatch.setattr(module, "clean", lambda: None)
    monkeypatch.setattr(module, "get_version", lambda: "0.1.0")
    if module_name == "scripts.build":
        monkeypatch.setattr(module, "ensure_vue_frontend", lambda: None)

    original_runner = module._run_bounded

    def compiler_stub(_command, **kwargs):
        return original_runner(
            [sys.executable, str(child), str(partial_dist), str(partial_build)],
            **kwargs,
        )

    monkeypatch.setattr(module, "_run_bounded", compiler_stub)

    with pytest.raises(SystemExit) as error:
        if module_name == "scripts.build":
            getattr(module, build_name)(target="Linux")
        else:
            getattr(module, build_name)(target="Linux")

    assert error.value.code == 124
    assert partial_dist.exists() is False
    assert partial_build.exists() is False
    assert (dist_root / "existing-output").read_text(encoding="utf-8") == "keep"
    assert (build_root / "existing-output").read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("module_name", ["scripts.build", "scripts.nuitka.build"])
def test_installer_iss_is_reclaimed_on_timeout(monkeypatch, tmp_path, module_name):
    # The existing installer finally path must remain intact for both scripts.
    module = __import__(module_name, fromlist=["_"])
    project_root = tmp_path
    dist_root = project_root / "dist"
    dist_root.mkdir()
    if module_name == "scripts.build":
        (dist_root / "OhMyMeme").mkdir()
    else:
        (dist_root / "OhMyMeme.dist").mkdir()
        monkeypatch.setattr(module.platform, "system", lambda: "Windows")
    installer_script = project_root / "scripts" / "installer" / "windows.iss"
    installer_script.parent.mkdir(parents=True)
    installer_script.write_text(
        '#define MyAppVersion "0.1.0"\n'
        '#define SourceDir "..\\\\..\\\\dist\\\\OhMyMeme"\n'
        "OutputDir=..\\\\..\\\\dist\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(module, "PROJECT_ROOT", project_root)
    monkeypatch.setattr(module, "BUILD_DIR", dist_root)
    monkeypatch.setattr(module, "find_iscc", lambda: "fake-iscc")
    if hasattr(module, "_ensure_lang_file"):
        monkeypatch.setattr(module, "_ensure_lang_file", lambda _iscc: None)

    def timeout_stub(_command, **_kwargs):
        raise SystemExit(124)

    monkeypatch.setattr(module, "_run_bounded", timeout_stub)
    with pytest.raises(SystemExit) as error:
        if module_name == "scripts.build":
            module.build_installer("0.1.0", target="Windows")
        else:
            module.build_installer("0.1.0")

    assert error.value.code == 124
    assert (dist_root / "ohmy meme.iss").exists() is False


def test_build_plugin_zip_round_trips_through_install(tmp_path):
    # Generated ZIP must install through the real transaction and resolve.
    package_root = packaging._module_name("source.qqnt")
    out = tmp_path / "qqnt.zip"
    result = packaging.build_plugin_zip("source.qqnt", "1.0.0", out)
    assert result["path"] == str(out)
    assert result["bytes"] == out.stat().st_size
    assert result["sha256"] == packaging._sha256_file(out)

    with zipfile.ZipFile(out) as archive:
        names = archive.namelist()
    assert "plugin.json" in names
    assert any(name.startswith(package_root + "/") for name in names)
    for name in names:
        assert (
            name == "plugin.json"
            or name.startswith(package_root + "/")
            or name == "LICENSE"
        )
    assert "pyproject.toml" not in names

    data = tmp_path / "data"
    entry = seeding.install_plugin(data, out)
    assert entry["id"] == "source.qqnt"
    assert entry["kind"] == "source"
    assert entry["package_root"] == package_root
    assert entry["capabilities"] == ("filesystem.read", "import.submit")
    assert seeding.resolve_plugin(data, "source.qqnt")["version"] == "1.0.0"


@pytest.mark.parametrize(
    ("provider_id", "modules"),
    [
        ("source.qqnt", []),
        ("source.telegram", ["cryptography", "PIL", "tgcrypto"]),
        ("source.douyin", ["curl_cffi", "gmssl"]),
        ("source.wechat", ["cryptography"]),
        ("sync.ftp", []),
        ("sync.s3", ["boto3", "botocore"]),
        ("sync.r2", ["boto3", "botocore"]),
        ("sync.webdav", []),
        ("transport.lan", []),
    ],
)
def test_plugin_zip_preserves_runtime_modules(tmp_path, provider_id, modules):
    # ZIP generation must preserve dependency admission metadata without changing identity.
    out = tmp_path / "plugin.zip"
    packaging.build_plugin_zip(provider_id, "1.0.0", out)
    with zipfile.ZipFile(out) as archive:
        meta = json.loads(archive.read("plugin.json"))
    repo = json.loads(
        (ROOT / "plugins" / provider_id / "plugin.json").read_text("utf-8")
    )
    assert meta["runtime_modules"] == repo["runtime_modules"] == modules
    for field in ("id", "entry", "api_version", "package_root", "capabilities"):
        assert meta[field] == repo[field]


@pytest.mark.parametrize("modules", [None, "boto3", ["a.b"], ["boto3", "boto3"], [{}]])
def test_plugin_zip_rejects_invalid_runtime_modules(tmp_path, monkeypatch, modules):
    # Invalid module roots must fail during packing, before an archive is emitted.
    source = tmp_path / "source"
    shutil.copytree(ROOT / "plugins/sync.s3", source)
    path = source / "plugin.json"
    meta = json.loads(path.read_text("utf-8"))
    meta["runtime_modules"] = modules
    path.write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(packaging, "_package_dir", lambda provider_id: source)
    with pytest.raises(packaging.PackagingError, match="runtime_modules"):
        packaging.build_plugin_zip("sync.s3", "1.0.0", tmp_path / "bad.zip")


def test_plugin_runtime_dependency_metadata():
    # Telegram 当前 IGE 路径必需 tgcrypto，不能伪装成可选加速。
    expected = {
        "source.telegram": {
            "cryptography>=41.0.0", "Pillow>=10.0.0", "tgcrypto>=1.2.5",
        },
        "source.douyin": {"curl_cffi>=0.7.4", "gmssl>=3.2.2"},
        "source.wechat": {"cryptography>=41.0.0"},
        "sync.s3": {"boto3>=1.28.0", "botocore>=1.31.0"},
        "sync.r2": {"boto3>=1.28.0", "botocore>=1.31.0"},
    }
    for provider_id, dependencies in expected.items():
        info = packaging._project_data(ROOT / "plugins" / provider_id, provider_id)
        assert set(info["dependencies"]) == dependencies
    telegram = packaging._project_data(
        ROOT / "plugins/source.telegram", "source.telegram"
    )
    assert "fast-crypto" not in telegram["project"].get("optional-dependencies", {})
    assert "tgcrypto>=1.2.5" in telegram["metadata_dependencies"]
    meta = json.loads((ROOT / "plugins/source.telegram/plugin.json").read_text("utf-8"))
    assert meta["runtime_modules"] == ["cryptography", "PIL", "tgcrypto"]


@pytest.mark.parametrize("plugin_path", PLUGIN_PATHS)
def test_staged_metadata_fixture_matches_declared_dependencies(plugin_path):
    # Existing dist-info files are test fixtures, not fresh wheel or license evidence.
    provider_id = Path(plugin_path).name
    info = packaging._project_data(ROOT / plugin_path, provider_id)
    metadata_path = (
        ROOT
        / "fixtures/plugin-parity/frozen-staging"
        / f"{info['distribution'].replace('-', '_')}-{info['project']['version']}.dist-info"
        / "METADATA"
    )
    metadata = Parser().parsestr(metadata_path.read_text("utf-8"))
    assert tuple(metadata.get_all("Requires-Dist", [])) == info["metadata_dependencies"]
    assert metadata.get_all("Provides-Extra", []) == list(
        info["project"].get("optional-dependencies", {})
    )


@pytest.mark.parametrize(
    ("modules", "expected"),
    [
        ([], []),
        (["cryptography"], ["cryptography"]),
        (["boto3", "botocore", "boto3"], ["boto3", "botocore"]),
    ],
)
def test_plugin_metadata_normalizes_runtime_modules(modules, expected):
    # Normalization retains API identity and deduplicates roots without mutating input.
    meta = {
        "id": "test.provider",
        "version": "1.0.0",
        "entry": "test_provider:create_plugin",
        "api_version": 1,
        "runtime_modules": modules,
    }
    before = list(modules)
    normalized = seeding._validate_meta(meta)
    assert normalized["api_version"] == 1
    assert normalized["runtime_modules"] == expected
    assert normalized["runtime_modules"] is not modules
    assert modules == before


@pytest.mark.parametrize("modules", [None, "boto3", ["a.b"], [""], [{}]])
def test_plugin_metadata_rejects_invalid_runtime_modules(modules):
    # A non-list or invalid root must not silently disappear from installed metadata.
    meta = {
        "id": "test.provider",
        "version": "1.0.0",
        "entry": "test_provider:create_plugin",
        "runtime_modules": modules,
    }
    with pytest.raises(seeding.PluginSeedError, match="invalid_runtime_modules"):
        seeding._validate_meta(meta)


def test_plugin_metadata_preserves_legacy_omission():
    # Legacy packages keep an omitted dependency list while gaining the default API.
    meta = {
        "id": "test.provider",
        "version": "1.0.0",
        "entry": "test_provider:create_plugin",
    }
    normalized = seeding._validate_meta(meta)
    assert normalized["api_version"] == 1
    assert "runtime_modules" not in normalized


@pytest.mark.parametrize("module_name", ["scripts.build", "scripts.nuitka.build"])
def test_frozen_host_collects_plugin_baseline_only(monkeypatch, tmp_path, module_name):
    # Inspect the compiler argv with all build and frontend execution replaced by mocks.
    import importlib

    module = importlib.import_module(module_name)
    commands = []
    monkeypatch.setattr(module, "BUILD_DIR", tmp_path)
    monkeypatch.setattr(module, "clean", lambda: None)
    monkeypatch.setattr(module, "_assert_external_helper_not_packaged", lambda: None)
    monkeypatch.setattr(module, "get_version", lambda: "1.0.0")
    monkeypatch.setattr(
        module,
        "_run_bounded",
        lambda command, **kwargs: commands.append(command)
        or SimpleNamespace(returncode=0),
    )
    if module_name == "scripts.build":
        monkeypatch.setattr(module, "check_pyinstaller", lambda: None)
        monkeypatch.setattr(module, "ensure_vue_frontend", lambda: None)
        module.build_pyinstaller(target="Windows")
        command = commands[0]
        hidden = [
            command[index + 1]
            for index, arg in enumerate(command)
            if arg == "--hidden-import"
        ]
        assert "ohmymeme.core.plugins.import_runtime" in hidden
        collections = [
            command[index + 1]
            for index, arg in enumerate(command)
            if arg == "--collect-all"
        ]
        assert {"boto3", "botocore", "curl_cffi"} <= set(collections)
        assert "gmssl" not in collections
        assert any(
            command[index : index + 2] == ["--exclude-module", "gmssl"]
            for index in range(len(command))
        )
    else:
        monkeypatch.setattr(module, "check_nuitka", lambda: None)
        module.build_nuitka(target="Windows")
        command = commands[0]
        assert "--include-module=ohmymeme.core.plugins.import_runtime" in command
        for package in ("boto3", "botocore"):
            for option in (
                "include-package",
                "include-package-data",
                "include-distribution-metadata",
            ):
                assert f"--{option}={package}" in command
        assert "--nofollow-import-to=gmssl" in command
    assert not any(
        "ohmymeme_plugin_" in argument or "collect-entry-point" in argument
        for argument in command
    )


def test_worker_abi_has_static_freezer_imports():
    # The frozen re-exec worker remains reachable through bootstrap's literal import.
    bootstrap = ast.parse((ROOT / "src/ohmymeme/app/bootstrap.py").read_text("utf-8"))
    assert any(
        isinstance(node, ast.ImportFrom)
        and node.module == "ohmymeme.core.plugins.runtime.worker"
        for node in ast.walk(bootstrap)
    )
    worker = ast.parse(
        (ROOT / "src/ohmymeme/core/plugins/runtime/worker.py").read_text("utf-8")
    )
    imports = {
        node.module for node in ast.walk(worker) if isinstance(node, ast.ImportFrom)
    }
    assert {
        "ohmymeme.core.plugins.contracts",
        "ohmymeme.core.plugins.network_config",
        "ohmymeme.core.plugins.runtime",
        "ohmymeme.core.plugins.runtime.channel",
    } <= imports


def test_host_metadata_and_plugin_test_dependencies():
    # Host contracts and macOS fallback are declared; source plugins stay test-only.
    tree = ast.parse((ROOT / "setup.py").read_text("utf-8"))
    setup = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "setup"
    )
    keywords = {keyword.arg: keyword.value for keyword in setup.keywords}
    assert ast.literal_eval(keywords["python_requires"]) == ">=3.12"
    dependencies = ast.literal_eval(keywords["install_requires"])
    assert "pydantic==2.11.7" in dependencies
    assert "watchdog>=4.0.0" in dependencies
    assert "pynput>=1.7.6; sys_platform == 'darwin'" in dependencies
    assert "-r requirements-test-plugins.txt" in (
        ROOT / "requirements-dev.txt"
    ).read_text("utf-8")
    lines = (ROOT / "requirements-test-plugins.txt").read_text("utf-8").splitlines()
    assert {line for line in lines if line.startswith("-e ")} == {
        f"-e ./{path}" for path in PLUGIN_PATHS
    }
    assert "-r requirements-dev.txt" in (ROOT / "environment.yml").read_text("utf-8")


@pytest.mark.parametrize("provider_id", ["source.qqnt", "sync.r2"])
def test_plugin_zip_import_ignores_editable_environment(tmp_path, provider_id):
    # Separate CI entry: ignore .pth/editable finders and reject sibling provider imports.
    out = tmp_path / "plugin.zip"
    packaging.build_plugin_zip(provider_id, "1.0.0", out)
    installed = seeding.install_plugin(tmp_path / "data", out)
    script = """
import importlib
import importlib.abc
import importlib.machinery
import pathlib
import sys
assert sys.flags.isolated and sys.flags.no_site
assert 'site' not in sys.modules
sys.path.extend([sys.argv[3], *sys.argv[5:]])
package_dir = pathlib.Path(sys.argv[1]).resolve()
class InstalledPluginsOnly(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith('ohmymeme_plugin_'):
            spec = importlib.machinery.PathFinder.find_spec(fullname, path or [str(package_dir)])
            if spec is None or not pathlib.Path(spec.origin).resolve().is_relative_to(package_dir):
                raise ImportError('provider outside isolated installation: ' + fullname)
            return spec
sys.meta_path.insert(0, InstalledPluginsOnly())
module = importlib.import_module(sys.argv[2])
assert pathlib.Path(module.__file__).resolve().is_relative_to(package_dir)
assert module.create_plugin().provider_id == sys.argv[4]
"""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            script,
            installed["package_dir"],
            installed["package_root"],
            str(ROOT / "src"),
            provider_id,
            sysconfig.get_path("purelib"),
            sysconfig.get_path("platlib"),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
