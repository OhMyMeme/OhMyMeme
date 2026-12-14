import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from ohmymeme.adapters.filesystem.assets import ResourceLocator


def test_source_locator_resolves_fixed_resources_without_creating_user_data(
    tmp_path,
):
    # Given: a source checkout and an absent user-data path.
    user_data_dir = tmp_path / "user-data"

    # When: the source locator is created while all filesystem I/O is forbidden.
    with (
        patch.object(Path, "exists", side_effect=AssertionError("filesystem read")),
        patch.object(Path, "mkdir", side_effect=AssertionError("filesystem write")),
        patch.object(Path, "open", side_effect=AssertionError("filesystem read")),
        patch.object(Path, "read_bytes", side_effect=AssertionError("filesystem read")),
        patch.object(Path, "read_text", side_effect=AssertionError("filesystem read")),
    ):
        locator = ResourceLocator.for_source(user_data_dir)

    # Then: fixed resources resolve while user data remains untouched.
    source_root = Path(__file__).resolve().parents[2] / "src"
    assert locator.package_root == source_root / "ohmymeme"
    assert locator.webui_dir == source_root / "webui"
    assert locator.resources_dir == source_root / "resources"
    assert locator.webui_dir.joinpath("vue.html").is_file()
    assert locator.resources_dir.joinpath("OhMyMeme.json").is_file()
    assert locator.resources_dir.joinpath("icon.png").is_file()
    assert locator.user_data_dir == user_data_dir
    assert not user_data_dir.exists()


def test_runtime_locator_selects_frozen_sidecar_without_executing_it(
    tmp_path, monkeypatch
):
    # 仅模拟启动器资源根，不能当作真实冻结产物验收。
    bundle = tmp_path / "bundle"
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    locator = ResourceLocator.for_runtime(tmp_path / "data")
    assert locator.worker_runtime_dir == bundle / "ohmymeme/worker-runtime"
    assert locator.webui_dir == bundle / "ohmymeme/webui"


def test_source_runtime_locator_keeps_checkout_sidecar_root(tmp_path):
    # 源码不会回退当前解释器目录寻找插件环境。
    locator = ResourceLocator(tmp_path / "src/ohmymeme", tmp_path / "data", False)
    assert locator.worker_runtime_dir == tmp_path / "cache/worker-runtime"
    custom = tmp_path / "src/worker-runtime"
    custom.mkdir(parents=True)
    assert locator.worker_runtime_dir == custom


def test_macos_app_locator_uses_resources_for_unmodified_sidecar(tmp_path, monkeypatch):
    contents = tmp_path / "OhMyMeme.app" / "Contents"
    monkeypatch.setattr(sys, "_MEIPASS", str(contents / "Frameworks"), raising=False)
    locator = ResourceLocator.for_runtime(tmp_path / "data")
    assert locator.worker_runtime_dir == contents / "Resources/worker-runtime"
    assert locator.webui_dir == contents / "Frameworks/ohmymeme/webui"


def test_compiled_runtime_uses_bundle_root_after_module_move(tmp_path, monkeypatch):
    from ohmymeme.adapters.filesystem import assets

    bundle = tmp_path / "bundle"
    path = bundle / "ohmymeme" / "adapters" / "filesystem" / "assets.py"
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(assets, "__compiled__", True, raising=False)
    monkeypatch.setattr(assets, "__file__", str(path))
    locator = ResourceLocator.for_runtime(tmp_path / "data")
    assert locator.webui_dir == bundle / "ohmymeme" / "webui"


def test_frozen_locator_resolves_simulated_package_resources_without_user_data_io(
    tmp_path,
):
    # Given: an isolated frozen bundle layout and absent user data.
    bundle_root = tmp_path / "bundle"
    package_root = bundle_root / "ohmymeme"
    (package_root / "webui").mkdir(parents=True)
    (package_root / "resources").mkdir()
    (package_root / "webui" / "vue.html").touch()
    (package_root / "resources" / "OhMyMeme.json").touch()
    (package_root / "resources" / "icon.png").touch()
    user_data_dir = tmp_path / "user-data"

    # When: the frozen locator is created while all filesystem I/O is forbidden.
    with (
        patch.object(Path, "exists", side_effect=AssertionError("filesystem read")),
        patch.object(Path, "mkdir", side_effect=AssertionError("filesystem write")),
        patch.object(Path, "open", side_effect=AssertionError("filesystem read")),
        patch.object(Path, "read_bytes", side_effect=AssertionError("filesystem read")),
        patch.object(Path, "read_text", side_effect=AssertionError("filesystem read")),
    ):
        locator = ResourceLocator.for_frozen(bundle_root, user_data_dir)

    # Then: package-contained resources resolve and user data remains absent.
    assert locator.package_root == package_root
    assert locator.webui_dir.joinpath("vue.html").is_file()
    assert locator.resources_dir.joinpath("OhMyMeme.json").is_file()
    assert locator.resources_dir.joinpath("icon.png").is_file()
    assert locator.user_data_dir == user_data_dir
    assert not user_data_dir.exists()
