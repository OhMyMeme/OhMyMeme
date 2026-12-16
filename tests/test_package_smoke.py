"""离线发布产物契约 smoke 测试。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.package_lifecycle import LifecycleViolation, validate_probes
from scripts.package_smoke import (
    ArtifactContract,
    ContractViolation,
    contract_report,
    validate_contract,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.mark.parametrize("prefix", ["release", "prerelease"])
def test_tag_package_versions_and_update_channel(monkeypatch, prefix):
    # 版本覆盖在安装包和发布契约中一致，预发布标签即使漏勾预发布也要过滤。
    from scripts.build import build_version_for_tag

    from ohmymeme.domain.update import parse_release

    tag = f"{prefix}-12.3.40"
    monkeypatch.setenv("OHMYMEME_BUILD_TAG", tag)
    assert build_version_for_tag(tag) == "12.3.40"
    row = contract_report("windows-x64")["targets"][0]
    assert row["filename"] == "OhMyMeme-12.3.40-setup.exe"
    assert row["updater_selectable"] == (prefix == "release")
    asset = {"name": row["filename"], "browser_download_url": "setup"}
    result = parse_release({"tag_name": tag, "assets": [asset]}, "Windows", "x86_64")
    if prefix == "release":
        assert result[:2] == ("12.3.40", (12, 3, 40))
    else:
        assert result is None


@pytest.mark.parametrize(
    "tag", ["release-1.2", "release-1.2.3-rc1", "v1.2.3", "prerelease-a.2.3"]
)
def test_build_rejects_invalid_tag(tag):
    from scripts.build import build_version_for_tag

    with pytest.raises(ValueError):
        build_version_for_tag(tag)


def test_tag_requires_all_linux_packages(tmp_path, monkeypatch):
    from scripts import build

    monkeypatch.setattr(build, "BUILD_DIR", tmp_path)
    for suffix in ("arm64.deb", "aarch64.AppImage"):
        (tmp_path / f"OhMyMeme-v1.2.3-{suffix}").write_bytes(b"package")
    with pytest.raises(FileNotFoundError, match="aarch64.rpm"):
        build.check_tag_packages("Linux", "1.2.3", "aarch64", "all")


def test_package_smoke_reads_version_from_new_package_authority():
    """Given package metadata, when smoke resolves a version, then it uses ohmymeme."""
    from scripts import package_smoke

    from ohmymeme import __version__

    assert package_smoke.VERSION_FILE == ROOT / "src" / "ohmymeme" / "__init__.py"
    assert package_smoke._version() == __version__


def test_package_smoke_reports_frozen_package_layout():
    """Given package scripts, when reporting, then frozen data targets are explicit."""
    report = contract_report(target="windows-x64")

    assert report["runtime_layout"] == {
        "entrypoint": "ohmymeme.composition.cli",
        "data_targets": [
            "ohmymeme/webui",
            "ohmymeme/resources",
            "ohmymeme/LICENSE",
        ],
    }


def test_package_smoke_requires_license_and_runtime_exclusions(
    monkeypatch, tmp_path
):
    """Given legal release inputs, reporting rejects a missing target or exclusion."""
    from scripts import package_smoke

    build_script = package_smoke.BUILD_SCRIPT.read_text(encoding="utf-8")
    stale_build_script = tmp_path / "build.py"
    stale_build_script.write_text(
        build_script.replace("ohmymeme/LICENSE", "ohmymeme/LEGAL-NOTICE", 1),
        encoding="utf-8",
    )
    monkeypatch.setattr(package_smoke, "BUILD_SCRIPT", stale_build_script)

    with pytest.raises(ContractViolation, match="frozen data target"):
        contract_report(target="windows-x64")


def test_package_smoke_rejects_plugin_payload_inside_host(monkeypatch, tmp_path):
    # 独立插件负载不能作为宿主资源树重新收集。
    from scripts import package_smoke

    build_script = package_smoke.BUILD_SCRIPT.read_text(encoding="utf-8")
    stale_build_script = tmp_path / "build.py"
    stale_build_script.write_text(
        build_script + '\nPLUGIN_TARGET = "ohmymeme/plugins/sample"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(package_smoke, "BUILD_SCRIPT", stale_build_script)

    with pytest.raises(ContractViolation, match="plugin payload"):
        contract_report(target="windows-x64")


def test_sdk_prefix_is_not_a_plugin_implementation_allowlist(monkeypatch, tmp_path):
    # 仅精确 SDK 可收集，同前缀未知实现也必须拒绝。
    from scripts import package_smoke

    source = package_smoke.BUILD_SCRIPT.read_text(encoding="utf-8")
    target = tmp_path / "build.py"
    target.write_text(
        source + '\nEXTRA = "ohmymeme_plugin_sdk_extra"\n', encoding="utf-8"
    )
    monkeypatch.setattr(package_smoke, "BUILD_SCRIPT", target)
    with pytest.raises(ContractViolation, match="frozen plugins"):
        contract_report(target="windows-x64")


def test_package_smoke_rejects_missing_appimage_arch_source_metadata(
    monkeypatch, tmp_path
):
    """Given a Linux source script, missing x64 AppImage metadata rejects it."""
    from scripts import package_smoke

    linux_build = package_smoke.LINUX_BUILD.read_text(encoding="utf-8")
    stale_linux_build = tmp_path / "build.sh"
    stale_linux_build.write_text(
        linux_build.replace("ARCH=x86_64 ./appimagetool", "./appimagetool", 1),
        encoding="utf-8",
    )
    monkeypatch.setattr(package_smoke, "LINUX_BUILD", stale_linux_build)

    with pytest.raises(
        ContractViolation,
        match="source metadata missing: ARCH=x86_64 ./appimagetool",
    ):
        contract_report(target="linux-appimage-x64")


def test_flat_source_modules_are_absent_and_legacy_import_fails():
    """Given the source root, when legacy modules are requested, then none load."""
    source_root = ROOT / "src"
    legacy_package = "src"
    legacy_module = legacy_package + ".main"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import importlib, sys; importlib.import_module(sys.argv[1])",
            legacy_module,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert not (source_root / "__init__.py").exists()
    assert not (source_root / "__main__.py").exists()
    assert list(source_root.glob("*.py")) == []
    assert result.returncode != 0
    assert "ModuleNotFoundError" in result.stderr


def test_package_smoke_rejects_legacy_pyinstaller_data_target(monkeypatch, tmp_path):
    """Given old data, reporting rejects the package contract."""
    from scripts import package_smoke

    build_script = package_smoke.BUILD_SCRIPT.read_text(encoding="utf-8")
    stale_build_script = tmp_path / "build.py"
    stale_build_script.write_text(
        build_script.replace("ohmymeme/webui", "src/webui", 1),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        package_smoke,
        "BUILD_SCRIPT",
        stale_build_script,
    )

    with pytest.raises(ContractViolation, match="frozen data target"):
        contract_report(target="windows-x64")


def test_contract_only_reports_six_release_targets():
    """Given repository contracts, when smoke runs, then six targets pass."""
    result = subprocess.run(
        ["mise", "run", "package-smoke", "--", "--contract-only"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["contract_only"] is True
    assert [row["target"] for row in report["targets"]] == [
        "windows-x64",
        "linux-appimage-x64",
        "linux-deb-amd64",
        "linux-rpm-x64",
        "macos-arm64",
        "macos-x86_64",
    ]
    assert all(row["valid"] for row in report["targets"])


def test_every_target_defines_required_non_skippable_lifecycle_probes():
    """Given all release targets, when loaded, then each owns six required probes."""
    for target in (
        "windows-x64",
        "linux-appimage-x64",
        "linux-deb-amd64",
        "linux-rpm-x64",
        "macos-arm64",
        "macos-x86_64",
    ):
        contract = ArtifactContract.default(target, "0.6.2")

        assert tuple(probe.phase for probe in contract.lifecycle_probes) == (
            "build",
            "install",
            "launch",
            "upgrade",
            "rollback",
            "uninstall",
        )
        assert all(probe.required for probe in contract.lifecycle_probes)
        assert all(
            probe.runner and probe.tool and probe.input
            for probe in contract.lifecycle_probes
        )
        assert all(
            probe.command and probe.observable and probe.cleanup
            for probe in contract.lifecycle_probes
        )
        assert contract.lifecycle_probes[0].input == "source tree"
        assert contract.lifecycle_probes[0].command.startswith(
            "python scripts/build.py"
        )
        assert contract.lifecycle_probes[3].input == "previous and candidate artifacts"


def test_contract_rejects_missing_lifecycle_probe():
    """Given a target contract, when a lifecycle probe is omitted, then it fails."""
    contract = ArtifactContract.default("windows-x64", "0.6.2")
    invalid = contract.with_metadata(lifecycle_probes=contract.lifecycle_probes[:-1])

    with pytest.raises(ContractViolation, match="lifecycle probes"):
        validate_contract(invalid)


def test_contract_rejects_skippable_lifecycle_probe():
    """Given a target contract, when a required probe is skippable, then it fails."""
    contract = ArtifactContract.default("linux-rpm-x64", "0.6.2")
    invalid = contract.with_metadata(
        lifecycle_probes=(
            contract.lifecycle_probes[0].with_field("required", False),
            *contract.lifecycle_probes[1:],
        )
    )

    with pytest.raises(ContractViolation, match="required"):
        validate_contract(invalid)


@pytest.mark.parametrize("field", ("command", "observable", "cleanup"))
def test_contract_rejects_incomplete_executable_lifecycle_probe(field):
    """Given a lifecycle probe, when its Todo 30 spec is absent, then it fails."""
    contract = ArtifactContract.default("linux-appimage-x64", "0.6.2")
    incomplete = contract.lifecycle_probes[0].with_field(field, "")
    invalid = contract.with_metadata(
        lifecycle_probes=(incomplete, *contract.lifecycle_probes[1:])
    )

    with pytest.raises(ContractViolation, match=field):
        validate_contract(invalid)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("runner", " "),
        ("tool", 1),
        ("input", " "),
        ("command", 1),
        ("observable", " "),
        ("cleanup", " "),
    ],
)
def test_contract_rejects_non_string_or_blank_lifecycle_text(field, value):
    """Given malformed lifecycle text, when validating, then the contract rejects it."""
    contract = ArtifactContract.default("linux-appimage-x64", "0.6.2")
    malformed = contract.lifecycle_probes[0].with_field(field, value)

    with pytest.raises(LifecycleViolation, match=field):
        validate_probes((malformed, *contract.lifecycle_probes[1:]))


def test_macos_bundle_id_is_derived_from_info_plist(monkeypatch, tmp_path):
    """Given a plist bundle ID, when loading macOS contracts, then it is derived."""
    from scripts import package_smoke

    plist = tmp_path / "Info.plist"
    plist.write_text(
        "<?xml version='1.0'?><plist><dict><key>CFBundleIdentifier</key>"
        "<string>com.example.derived</string></dict></plist>",
        encoding="utf-8",
    )
    monkeypatch.setattr(package_smoke, "MACOS_INFO_PLIST", plist)

    assert ArtifactContract.default("macos-arm64", "0.6.2").bundle_id == (
        "com.example.derived"
    )


def test_macos_bundle_id_is_read_from_build_input(monkeypatch, tmp_path):
    """Given a drifted Info.plist, when reporting, then it rejects the build input."""
    from scripts import package_smoke

    plist = tmp_path / "Info.plist"
    plist.write_text(
        "<?xml version='1.0'?><plist><dict><key>CFBundleIdentifier</key>"
        "<string>com.example.drift</string></dict></plist>",
        encoding="utf-8",
    )
    monkeypatch.setattr(package_smoke, "MACOS_INFO_PLIST", plist)

    with pytest.raises(ContractViolation, match="bundle id"):
        contract_report(target="macos-arm64")


@pytest.mark.parametrize(
    ("errors", "expected_code", "waits"),
    [
        (["Resource busy", ""], 0, [3]),
        (["Resource busy"] * 3, 1, [3, 9]),
        (["Permission denied"], 1, []),
    ],
)
def test_dmg_retries_only_transient_busy_errors(
    monkeypatch, errors, expected_code, waits
):
    # 真实创建进程由合成结果代替，确保永久错误与重试耗尽时仍然失败。
    from scripts import build

    delays = []
    outcomes = iter(errors)

    def run(command, **kwargs):
        error = next(outcomes)
        stderr = f"hdiutil: create failed - {error}\n" if error else ""
        return subprocess.CompletedProcess(command, int(bool(error)), stderr=stderr)

    monkeypatch.setattr(build, "_run_bounded", run)
    monkeypatch.setattr(build.time, "sleep", delays.append)
    assert build._create_dmg(["hdiutil", "create"]).returncode == expected_code
    assert delays == waits


def test_macos_packaging_copies_bundle_id_build_input(monkeypatch, tmp_path):
    """Given a macOS app, when DMG staging runs, then it copies Info.plist."""
    from scripts import build

    project = tmp_path / "project"
    template = project / "scripts" / "installer" / "macos" / "Info.plist"
    template.parent.mkdir(parents=True)
    template.write_text("bundle input", encoding="utf-8")
    contents = tmp_path / "dist" / "OhMyMeme.app" / "Contents"
    contents.mkdir(parents=True)

    class Result:
        returncode = 0
        stderr = ""

    monkeypatch.setattr(build, "PROJECT_ROOT", project)
    monkeypatch.setattr(build, "BUILD_DIR", tmp_path / "dist")
    monkeypatch.setattr(build, "_run_bounded", lambda *args, **kwargs: Result())
    monkeypatch.setattr(build.os, "symlink", lambda *args: None)

    build.build_macos_packages("0.6.2", arch="arm64")

    assert (contents / "Info.plist").read_text(encoding="utf-8") == "bundle input"


def test_linux_freeze_explicitly_includes_pynput_x11_backends(monkeypatch, tmp_path):
    from scripts import build

    commands = []

    class Result:
        returncode = 0

    monkeypatch.setattr(build, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(build, "BUILD_DIR", tmp_path / "dist")
    monkeypatch.setattr(build, "check_pyinstaller", lambda: None)
    monkeypatch.setattr(build, "ensure_vue_frontend", lambda: None)
    monkeypatch.setattr(build, "clean", lambda: None)
    monkeypatch.setattr(build, "get_version", lambda: "0.6.2")
    monkeypatch.setattr(build, "_add_linux_gi_flags", lambda cmd, sep: None)

    def record(command, **kwargs):
        commands.append(command)
        return Result()

    monkeypatch.setattr(build, "_run_bounded", record)

    assert build.build_pyinstaller(target="Linux") == "0.6.2"
    (command,) = commands
    hidden_imports = {
        value for flag, value in zip(command, command[1:]) if flag == "--hidden-import"
    }
    assert {"pynput.keyboard._xorg", "pynput.mouse._xorg"} <= hidden_imports


def test_contract_rejects_wrong_architecture():
    """Given an AppImage artifact, when architecture drifts, then validation fails."""

    contract = ArtifactContract.default("linux-appimage-x64", "0.6.2")
    invalid = contract.with_metadata(architecture="arm64")

    with pytest.raises(ContractViolation, match="architecture"):
        validate_contract(invalid)


def test_contract_rejects_missing_required_resource():
    """Given a DMG contract, when its resource is missing, then validation fails."""

    contract = ArtifactContract.default("macos-arm64", "0.6.2")
    invalid = contract.with_metadata(resources=())

    with pytest.raises(ContractViolation, match="resource"):
        validate_contract(invalid)


@pytest.mark.parametrize(
    ("target", "field", "value"),
    [
        ("windows-x64", "app_id", "wrong-app-id"),
        ("linux-rpm-x64", "license", "MIT"),
        ("macos-x86_64", "bundle_id", "com.example.drift"),
    ],
)
def test_contract_rejects_identity_and_metadata_drift(target, field, value):
    """Given an artifact, when identity metadata drifts, then validation fails."""

    contract = ArtifactContract.default(target, "0.6.2")
    invalid = contract.with_metadata(**{field: value})

    with pytest.raises(ContractViolation, match=field.replace("_", " ")):
        validate_contract(invalid)


def test_nightly_release_is_never_selected_as_stable():
    """Given a nightly release, when stable parsing runs, then it is rejected."""
    from ohmymeme.domain.update import parse_release

    release = {
        "tag_name": "nightly",
        "prerelease": False,
        "assets": [{"name": "OhMyMeme-nightly-setup.exe", "browser_download_url": "x"}],
    }

    assert parse_release(release, "Windows", "x86_64") is None


def test_linux_updater_selects_only_appimage():
    """Given Linux release assets, when selection runs, then deb and rpm are ignored."""
    from ohmymeme.domain.update import parse_release

    assets = [
        {"name": "OhMyMeme-v0.6.2-amd64.deb", "browser_download_url": "deb"},
        {"name": "OhMyMeme-v0.6.2-x86_64.rpm", "browser_download_url": "rpm"},
        {
            "name": "OhMyMeme-v0.6.2-x86_64.AppImage",
            "browser_download_url": "appimage",
        },
    ]

    parsed = parse_release({"tag_name": "v0.6.2", "assets": assets}, "Linux", "x86_64")
    assert parsed[2] == "appimage"
    assets.append(
        {"name": "OhMyMeme-v1.0.0-aarch64.AppImage", "browser_download_url": "arm"}
    )
    release = {"tag_name": "release-1.0.0", "assets": assets}
    assert parse_release(release, "Linux", "arm64")[2] == "arm"


def test_nightly_contracts_are_not_updater_selectable():
    """Given nightly contracts, when reported, then none joins the stable updater."""
    from scripts.package_smoke import contract_report

    report = contract_report(channel="nightly")

    assert all(row["channel"] == "nightly" for row in report["targets"])
    assert not any(row["updater_selectable"] for row in report["targets"])


@pytest.mark.parametrize(
    "workflow",
    [".github/workflows/build.yml", ".github/workflows/nightly.yml"],
)
def test_release_workflows_run_contract_smoke_before_upload(workflow):
    """Given a release workflow, when built, then smoke runs before upload."""
    content = (ROOT / workflow).read_text(encoding="utf-8")

    assert content.count("Package contract smoke") == 3
    assert content.count("--contract-only") == 3
    assert content.index("Package contract smoke") < content.index("Upload artifact")
