import io

from PIL import Image

from ohmymeme.composition.container import Container
from ohmymeme.adapters.config_store import Config
from ohmymeme.domain import TaskKind, TaskState
from ohmymeme.domain.imports import ImportBytes


def _png_bytes():
    # 内存生成最小 PNG，避免依赖外部夹具文件。
    output = io.BytesIO()
    Image.new("RGB", (3, 3), "red").save(output, "PNG")
    return output.getvalue()


def test_backup_roundtrip_preserves_metadata_and_rejects_nonempty_restore(tmp_path):
    source = Container(tmp_path / "source")
    try:
        # 通过真实导入链路创建带标签、收藏与分组的表情。
        result = source.create_import_sink().import_bytes(
            ImportBytes(_png_bytes(), "fixture.png")
        )
        meme_id = result.imported_ids[0]
        assert source.catalog.set_meme_tags(meme_id, ["tag"])
        assert source.catalog.toggle_favorite(meme_id)
        assert source.catalog.add_to_collection(meme_id, "group")

        # 备份由操作协调器执行，完成后按相对路径拼出归档位置。
        assert source.backups.start()["ok"] is True
        source.operations.wait(TaskKind.BACKUP_CREATE, 5)
        state = source.backups.get_progress()
        assert state["status"] == "done", state
        path = source.backups.directory / state["result"]["path"]
        assert path.is_file()

        # 非空库不能再次进入恢复流程。
        assert source.backups.start(str(path))["ok"] is False
    finally:
        source.close()

    destination = Container(tmp_path / "destination")
    try:
        # 空库恢复归档，标签、收藏、分组与媒体文件都应保留。
        assert destination.backups.start(str(path))["ok"] is True
        destination.operations.wait(TaskKind.BACKUP_RESTORE, 5)
        state = destination.backups.get_progress()
        assert state["status"] == "done", state
        assert destination.db.get_meme_tags(meme_id) == ["tag"]
        assert destination.db.is_favorite(meme_id)
        assert destination.db.get_collections()[0][1] == "group"
        row = destination.db.get_by_id(meme_id)
        assert destination.assets.resolve(row["filename"], row["rel_path"]).is_file()
    finally:
        destination.close()


def test_backup_info_reports_default_directory_and_rejects_unsafe_delete(tmp_path):
    container = Container(tmp_path / "app")
    try:
        # 默认备份目录位于数据根下，且尚未产生任何备份状态。
        info = container.backups.get_info()
        assert info["ok"] is True
        assert info["custom"] is False
        assert info["directory"] == str(container.config.data_dir / "backups")
        assert container.backups.delete("../evil.zip")["ok"] is False
        assert container.backups.get_progress()["status"] == "idle"
    finally:
        container.close()


def test_backup_directory_survives_config_reload(tmp_path):
    app = Container(tmp_path / "app")
    try:
        # 自定义备份目录必须进入持久配置，重启后不丢。
        custom = tmp_path / "backups"
        assert app.backups.set_directory(str(custom))["ok"] is True
        assert app.config.get("backup_dir") == str(custom.resolve())
        root = tmp_path / "app"
        reloaded = Config(root / "config.json", root / "data")
        assert reloaded.get("backup_dir") == str(custom.resolve())
    finally:
        app.close()


def test_backup_restore_reports_invalid_package_without_leaking_path(tmp_path):
    app = Container(tmp_path / "app")
    try:
        # worker 失败只回传稳定错误码与通用文案，不带原始路径。
        broken = tmp_path / "broken.zip"
        broken.write_bytes(b"not a zip")
        assert app.backups.start(str(broken))["ok"] is True
        app.operations.wait(TaskKind.BACKUP_RESTORE, 5)
        state = app.backups.get_progress()
        assert state["status"] == "error", state
        assert state["error_code"] == "invalid_package"
        assert str(broken) not in state["error"]
        snapshot = app.operations.query(TaskKind.BACKUP_RESTORE)
        assert snapshot is not None
        assert snapshot.state is TaskState.FAILED
        assert snapshot.error == "invalid_package"
    finally:
        app.close()
