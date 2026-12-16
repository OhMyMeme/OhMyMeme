from pathlib import Path

from ohmymeme.adapters.filesystem.storage_stats import storage_statistics
from ohmymeme.presentation.desktop.api.shared import _storage_dir_validation


def test_storage_settings_rejects_network_path_and_preserves_local_validation(tmp_path):
    old = tmp_path / "old-cache"
    old.mkdir()

    assert _storage_dir_validation(
        str(tmp_path / "new-cache"), str(old), (tmp_path / "data",)
    ) == (True, "")
    assert _storage_dir_validation("https://evil.example/cache", str(old), ()) == (
        False,
        "请选择绝对路径",
    )


def test_storage_settings_validation_keeps_protected_roots_closed(tmp_path):
    old = tmp_path / "old-cache"
    data = tmp_path / "data"
    old.mkdir()
    data.mkdir()

    assert _storage_dir_validation(str(data), str(old), (data,))[0] is False
    assert Path(old).exists()


def test_storage_statistics_exclude_only_the_root_delete_stage(tmp_path):
    stage_name = f".delete-{'a' * 32}.tmp"
    for path, content in (
        (f"{stage_name}/nested/staged.png", b"staged"),
        (f"live/{stage_name}/ordinary.png", b"ordinary"),
        (".delete-other.tmp/ordinary.png", b"ordinary"),
    ):
        file = tmp_path / path
        file.parent.mkdir(parents=True)
        file.write_bytes(content)

    assert storage_statistics(tmp_path) == (2, 16)
