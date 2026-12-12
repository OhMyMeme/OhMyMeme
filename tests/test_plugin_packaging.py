"""宿主元数据与构建资源生命周期；扩展 ZIP 覆盖归 SDK2 包测试。"""

import hashlib
import io
import os
import shutil
import subprocess
import sys
from email.parser import Parser
from pathlib import Path

import pytest
from setuptools import build_meta

ROOT = Path(__file__).resolve().parents[1]


def test_root_metadata_carries_only_owned_pep639_license_file(tmp_path):
    # 宿主元数据只声明根许可证，不冒充插件或第三方许可证据。
    project = tmp_path / "host"
    project.mkdir()
    for name in ("LICENSE", "README.md", "pyproject.toml"):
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
    assert (dist_info / "licenses/LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()
    assert sorted(path.name for path in (dist_info / "licenses").iterdir()) == ["LICENSE"]


@pytest.mark.parametrize("module_name", ["scripts.build", "scripts.nuitka.build"])
def test_build_timeout_is_captured_and_rejected(monkeypatch, module_name):
    # 构建超时保留原有退出码和有界执行约定。
    module = __import__(module_name, fromlist=["_"])
    buildlib = __import__("scripts.buildlib", fromlist=["_"])
    captured = []

    def timeout_stub(command, **kwargs):
        captured.append({"command": command, "timeout": kwargs.get("timeout")})
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(buildlib.subprocess, "run", timeout_stub)
    monkeypatch.setattr(buildlib, "BUILD_TIMEOUT", 0.2)
    with pytest.raises(SystemExit) as error:
        module._run_bounded(["hung-build"])
    assert error.value.code == 124
    assert captured == [{"command": ["hung-build"], "timeout": 0.2}]

    monkeypatch.undo()
    monkeypatch.setattr(buildlib, "BUILD_TIMEOUT", 0.2)
    with pytest.raises(SystemExit) as error:
        module._run_bounded([sys.executable, "-c", "import time; time.sleep(30)"])
    assert error.value.code == 124


def _write_hung_child(path, body):
    # 真实进程用例仅保留定义，本轮不执行。
    path.write_text("import time\nfrom pathlib import Path\n" + body + "time.sleep(30)\n", encoding="utf-8")


@pytest.mark.parametrize("module_name,build_name,check_name", [
    ("scripts.build", "build_pyinstaller", "check_pyinstaller"),
    ("scripts.nuitka.build", "build_nuitka", "check_nuitka"),
])
def test_compiler_timeout_reclaims_owned_outputs_and_preserves_existing(
    monkeypatch, tmp_path, module_name, build_name, check_name
):
    # 超时只回收本次构建输出，保留既有用户文件。
    module = __import__(module_name, fromlist=["_"])
    buildlib = __import__("scripts.buildlib", fromlist=["_"])
    build_root, dist_root = tmp_path / "build", tmp_path / "dist"
    build_root.mkdir()
    dist_root.mkdir()
    (build_root / "existing-output").write_text("keep", encoding="utf-8")
    (dist_root / "existing-output").write_text("keep", encoding="utf-8")
    partial_dist, partial_build = dist_root / "partial-output", build_root / "partial-output"
    child = tmp_path / "hung-compiler.py"
    _write_hung_child(child, "import sys\nfor value in sys.argv[1:]:\n    output = Path(value)\n    output.mkdir(parents=True, exist_ok=True)\n    (output / 'partial.marker').write_text('partial', encoding='utf-8')\n")
    for name, value in {"PROJECT_ROOT": tmp_path, "BUILD_DIR": dist_root, "PACKAGE_DIR": tmp_path,
                        "SRC_DIR": tmp_path / "src", "PYTHON": sys.executable}.items():
        monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(buildlib, "BUILD_TIMEOUT", 0.2)
    monkeypatch.setattr(module, check_name, lambda: None)
    monkeypatch.setattr(module, "clean", lambda: None)
    monkeypatch.setattr(module, "get_version", lambda: "0.1.0")
    if module_name == "scripts.build":
        monkeypatch.setattr(module, "ensure_vue_frontend", lambda: None)
    original_runner = module._run_bounded

    def compiler_stub(_command, **kwargs):
        return original_runner([sys.executable, str(child), str(partial_dist), str(partial_build)], **kwargs)

    monkeypatch.setattr(module, "_run_bounded", compiler_stub)
    with pytest.raises(SystemExit) as error:
        getattr(module, build_name)(target="Linux")
    assert error.value.code == 124
    assert not partial_dist.exists() and not partial_build.exists()
    assert (dist_root / "existing-output").read_text("utf-8") == "keep"
    assert (build_root / "existing-output").read_text("utf-8") == "keep"


@pytest.mark.parametrize("module_name", ["scripts.build", "scripts.nuitka.build"])
def test_installer_iss_is_reclaimed_on_timeout(monkeypatch, tmp_path, module_name):
    # 安装脚本临时文件仍在失败路径回收。
    module = __import__(module_name, fromlist=["_"])
    dist_root = tmp_path / "dist"
    dist_root.mkdir()
    if module_name == "scripts.build":
        (dist_root / "OhMyMeme").mkdir()
    else:
        (dist_root / "OhMyMeme.dist").mkdir()
        monkeypatch.setattr(module.platform, "system", lambda: "Windows")
    installer_script = tmp_path / "scripts/installer/windows.iss"
    installer_script.parent.mkdir(parents=True)
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(module, "BUILD_DIR", dist_root)
    from scripts import buildlib

    reference = r"compiler:Languages\ChineseSimplified.isl"
    installer_script.write_text(reference, encoding="utf-8")
    compiler = tmp_path / "Program Files" / "ISCC.exe"
    monkeypatch.setattr(module, "find_iscc", lambda: compiler)
    data = b"language"
    monkeypatch.setattr(buildlib, "_LANG_SHA256", hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(buildlib.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(data))

    def timeout_stub(_command, **_kwargs):
        script = Path(_command[1])
        language = Path(script.read_text("utf-8-sig"))
        assert language.is_relative_to(dist_root) and language.read_bytes() == data
        raise SystemExit(124)

    monkeypatch.setattr(module, "_run_bounded", timeout_stub)
    with pytest.raises(SystemExit) as error:
        if module_name == "scripts.build":
            module.build_installer("0.1.0", target="Windows")
        else:
            module.build_installer("0.1.0")
    assert error.value.code == 124
    assert not compiler.parent.exists()
    assert not list(dist_root.glob("inno-*"))

    # 断网时可复用上次已校验的语言文件，缓存损坏则拒绝编译。
    monkeypatch.setattr(buildlib.urllib.request, "urlopen", lambda *a, **kw: pytest.fail())
    with buildlib.installer_script(compiler, reference, dist_root) as script:
        assert Path(script.read_text("utf-8-sig")).read_bytes() == data
    next((tmp_path / "cache/inno").glob("*.isl")).write_bytes(b"bad")
    with pytest.raises(ValueError, match="SHA-256"):
        with buildlib.installer_script(compiler, reference, dist_root):
            pytest.fail("corrupt cache accepted")


def test_installer_rejects_unverified_translation(monkeypatch, tmp_path):
    # 下载异常内容不能交给编译器，也不残留临时文件。
    from scripts import buildlib

    monkeypatch.setattr(buildlib.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(b"bad"))
    output = tmp_path / "dist"
    output.mkdir()
    with pytest.raises(ValueError, match="SHA-256"):
        with buildlib.installer_script(
            tmp_path / "ISCC.exe", r"compiler:Languages\ChineseSimplified.isl", output
        ):
            pytest.fail("unverified translation accepted")
    assert not list(output.iterdir())
    assert not (tmp_path / "cache").exists()
