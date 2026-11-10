import shutil
import subprocess
import sys
import zipfile
from pathlib import Path


# 在临时副本中构建，确保标记实际进入 wheel，不污染 SDK 源目录。
def test_wheel_contains_typing_marker_and_public_ui_policy(tmp_path):
    sdk = Path(__file__).resolve().parents[1]
    project = tmp_path / "sdk"
    project.mkdir()
    shutil.copy2(sdk / "pyproject.toml", project / "pyproject.toml")
    shutil.copytree(
        sdk / "src",
        project / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"),
    )
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from setuptools.build_meta import build_wheel; build_wheel('dist')",
        ],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    )
    (wheel,) = (project / "dist").glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        assert archive.read("ohmymeme_plugin_sdk/py.typed") == b""
        assert "ohmymeme_plugin_sdk/ui_policy.py" in archive.namelist()
