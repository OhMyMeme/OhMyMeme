import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ohmymeme.composition.container import Container  # noqa: E402


def test_starts_with_unavailable_configured_cache_dir(tmp_path):
    # 配置的存储盘缺席时容器仍可构建，激活目录退回默认缓存目录
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    configured = str(blocker / "memes")
    root = tmp_path / "app"
    root.mkdir()
    (root / "config.json").write_text(
        json.dumps({"cache_dir": configured}), encoding="utf-8"
    )

    container = Container(root)
    try:
        assert container.config.get("cache_dir") == configured
        assert container.assets.cache_dir == root / "data" / "cache"
        assert container.db.search() == []
    finally:
        container.close()


def test_base_library_without_installed_plugins_or_worker_start(tmp_path, monkeypatch):
    # 无插件也可本地导入、查询和发布清单；不执行 GUI/剪贴板验收。
    import io

    from PIL import Image

    from ohmymeme.domain.imports import ImportBytes
    from ohmymeme.adapters.plugins.isolated_runtime import Supervisor

    def unexpected_worker(*_args, **_kwargs):
        raise AssertionError("base library started a plugin worker")

    monkeypatch.setattr(Supervisor, "start", unexpected_worker)
    container = Container(tmp_path / "base-app")
    try:
        assert container.extensions.list_plugins() == []
        assert container.extensions.object_stores() == []
        image = io.BytesIO()
        Image.new("RGB", (3, 3), "teal").save(image, "PNG")
        result = container.create_import_sink().import_bytes(
            ImportBytes(image.getvalue(), "fixture.png")
        )
        assert len(result.imported_ids) == 1
        assert len(container.db.search(keyword="fixture")) == 1
        manifest = container._extension_snapshot()
        actual = container._extension_describe(list(result.imported_ids))[0]
        assert manifest["memes"][0]["filename"] == actual["filename"]
        assert (
            container.assets.resolve(actual["filename"]).read_bytes()
            == image.getvalue()
        )
    finally:
        container.close()


def test_repository_cache_expiry_and_identity(tmp_path, monkeypatch):
    # 使用独立时钟验证过期回退期限和异常索引隔离。
    from unittest.mock import Mock

    from ohmymeme.application.plugin import repositories
    from ohmymeme.domain.errors import GitHubSourceError
    from ohmymeme.domain.plugin_repository import OFFICIAL_URL

    clock = Mock()
    now = 1900000000
    clock.time.return_value = now
    monkeypatch.setattr(repositories, "time", clock)
    container = Container(tmp_path)
    try:
        service = container.extensions.repositories
        source = Mock()
        monkeypatch.setattr(service, "_source", lambda: source)
        index = {
            "schema_version": 1,
            "repository": {"url": OFFICIAL_URL, "name": "test"},
            "plugins": [],
        }
        source.read_index.return_value = index
        service.discover("official")
        source.read_index.side_effect = GitHubSourceError("github_request_failed")
        clock.time.return_value = now + 899
        assert service.discover("official")["cache"]["state"] == "fresh"
        clock.time.return_value += 1
        assert service.discover("official")["cache"] == {
            "fetched_at": now,
            "state": "stale",
            "reason": "github_request_failed",
        }
        clock.time.return_value = now + 7 * 86400 + 1
        with pytest.raises(GitHubSourceError, match="github_request_failed"):
            service.discover("official")
        clock.time.return_value = now
        index["repository"]["url"] = "https://github.com/other/other.git"
        service.store.cache_index(OFFICIAL_URL, "anonymous", index, now)
        with pytest.raises(GitHubSourceError, match="github_request_failed"):
            service.discover("official")
    finally:
        container.close()


def test_repository_access_and_cached_discovery(tmp_path, monkeypatch):
    # 走真实装配、加密和索引校验，只替换网络与机器标识。
    import base64
    import http.client
    import io
    import time
    from unittest.mock import Mock

    from ohmymeme.domain.errors import GitHubSourceError
    from ohmymeme.domain.plugin_repository import OFFICIAL_URL

    monkeypatch.setattr(
        "ohmymeme.adapters.security.secret_box.get_machine_id", lambda: "synthetic"
    )
    opener = Mock()
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: opener)
    index = {
        "schema_version": 1,
        "repository": {"url": OFFICIAL_URL, "name": "test"},
        "plugins": [],
    }

    def reply():
        encoded = base64.b64encode(json.dumps(index).encode()).decode()
        return io.BytesIO(
            json.dumps(
                {
                    "type": "file",
                    "path": "index.json",
                    "encoding": "base64",
                    "content": encoded,
                }
            ).encode()
        )

    container = Container(tmp_path)
    try:
        service = container.extensions.repositories
        opener.open.side_effect = lambda *_a, **_kw: reply()
        with ThreadPoolExecutor(max_workers=3) as pool:
            rows = list(pool.map(service.discover, ["official"] * 3))
        assert sum("cache" in row for row in rows) == 2
        assert opener.open.call_count == 1
        assert not opener.open.call_args.args[0].has_header("Authorization")
        opener.open.side_effect = http.client.IncompleteRead(b"partial")
        notice = service.discover("official", force=True)["cache"]
        assert notice["reason"] == "github_request_failed"
        opener.open.side_effect = lambda *_a, **_kw: reply()
        opener.open.reset_mock()
        token = "synthetic_token_1234"
        assert service.update_token(token) == {"ok": True, "configured": True}
        assert token not in (tmp_path / "data/github-token.json").read_text()
        assert token not in str(container.config.to_dict())
        assert "cache" not in service.discover("official")
        request = opener.open.call_args.args[0]
        assert request.get_header("Authorization") == "Bearer " + token
        assert opener.open.call_count == 1
        cached = next((tmp_path / "data/plugin-index-cache").glob("*.json"))
        content = cached.read_text(encoding="utf-8")
        assert OFFICIAL_URL not in content and token not in content
    finally:
        container.close()

    container = Container(tmp_path)
    try:
        service = container.extensions.repositories
        assert service.discover("official")["cache"]["state"] == "fresh"
        assert opener.open.call_count == 1
        response = io.BytesIO(b"")
        response.status = 429
        response.headers = {"Retry-After": "90"}
        opener.open.side_effect = [response]
        notice = service.discover("official", force=True)["cache"]
        assert notice["state"] == "stale" and notice["reason"] == "github_rate_limited"
        assert notice["retry_at"] > time.time()
        with pytest.raises(GitHubSourceError, match="github_rate_limited"):
            service.inspect("official", "example.plugin", "1.0.0")
        assert opener.open.call_count == 2
        service.update_token(None)
        assert not service.token_status()["configured"]
        opener.open.side_effect = OSError("offline")
        with pytest.raises(GitHubSourceError, match="github_request_failed"):
            service.discover("official")
        assert opener.open.call_count == 3
    finally:
        container.close()


def test_manifest_concurrent_containers_keep_owned_dependencies(tmp_path, monkeypatch):
    # 两个实例同时读库和发布，不修改模块级兼容 getter
    from ohmymeme.application.library import manifest
    from ohmymeme.adapters.filesystem.manifest_store import ManifestFiles
    from ohmymeme.adapters.filesystem.journal import atomic_json_write

    first = Container(tmp_path / "first")
    second = Container(tmp_path / "second")
    barrier = threading.Barrier(2)
    original_write = manifest.write
    def overlapping_write(data, files):
        # 强制两个实例的写入阶段重叠
        barrier.wait(timeout=5)
        original_write(data, files)

    assert not hasattr(manifest, "get_config")
    assert not hasattr(manifest, "get_db")
    monkeypatch.setattr(manifest, "write", overlapping_write)
    try:
        for container, name in ((first, "first"), (second, "second")):
            container.db.add_meme(name + ".png", file_hash=name[0] * 64)

        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = [
                executor.submit(container.build_manifest)
                for container in (first, second)
            ]
            for job in jobs:
                job.result(timeout=10)
        assert manifest.load(ManifestFiles(first.assets, atomic_json_write))["memes"][0]["filename"] == "first.png"
        assert (
            manifest.load(ManifestFiles(second.assets, atomic_json_write))["memes"][0]["filename"] == "second.png"
        )

        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = [
                executor.submit(
                    container._write_manifest_data,
                    {
                        "version": 5,
                        "memes": [],
                        "collections": [{"name": name, "filenames": []}],
                    },
                )
                for container, name in ((first, "one"), (second, "two"))
            ]
            for job in jobs:
                job.result(timeout=10)
        assert manifest.load(ManifestFiles(first.assets, atomic_json_write))["collections"][0]["name"] == "one"
        assert manifest.load(ManifestFiles(second.assets, atomic_json_write))["collections"][0]["name"] == "two"
        assert first._manifest_lock is not second._manifest_lock
    finally:
        first.close()
        second.close()


def test_manifest_publication_lock_covers_database_read_and_direct_write(
    tmp_path, monkeypatch
):
    # 读取旧投影期间阻止直接发布，保证后续新投影不会被旧构建覆盖
    from ohmymeme.application.library import manifest

    container = Container(tmp_path / "app")
    reading = threading.Event()
    release = threading.Event()
    writer_started = threading.Event()
    writing = threading.Event()
    original_search = container.db.search
    original_write = manifest.write

    def blocked_search(*args, **kwargs):
        # 暂停在构建最早的数据库读取阶段
        reading.set()
        assert release.wait(timeout=5)
        return original_search(*args, **kwargs)

    def observed_write(data, files):
        # 观察实际文件发布是否过早进入
        writing.set()
        original_write(data, files)

    def direct_write():
        # 与构建并发提交一个新清单
        writer_started.set()
        container._write_manifest_data({"version": 5, "memes": [], "collections": []})

    monkeypatch.setattr(container.db, "search", blocked_search)
    monkeypatch.setattr(manifest, "write", observed_write)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            build = executor.submit(container.build_manifest)
            try:
                assert reading.wait(timeout=5)
                write = executor.submit(direct_write)
                assert writer_started.wait(timeout=5)
                assert not writing.wait(timeout=0.1)
            finally:
                release.set()
            build.result(timeout=5)
            write.result(timeout=5)
        # 同线程重入发布锁可立即提交，不能使用非重入协调器
        with container._manifest_lock:
            container._write_manifest_data(
                {"version": 5, "memes": [], "collections": []}
            )
        assert container.assets.manifest_path.exists()
    finally:
        release.set()
        container.close()


def test_containers_isolate_config_database_and_manifest(tmp_path):
    first = Container(tmp_path / "first")
    second = Container(tmp_path / "second")
    try:
        assert first.config is not second.config
        assert first.db is not second.db
        assert first.config.config_dir != second.config.config_dir
        assert first.db._db_path != second.db._db_path
        first.config.set("hotkey", "Ctrl+Shift+X")
        first.config.save()
        first.db.add_meme("first.png", file_hash="a" * 64)
        first.build_manifest()
        assert first.assets.manifest_path.exists()
        assert not second.assets.manifest_path.exists()
        assert second.config.get("hotkey") == "Ctrl+Alt+N"
        assert second.db.count() == 0
    finally:
        first.close()
        second.close()


def test_container_routes_extensions_through_its_operation_coordinator(tmp_path):
    container = Container(tmp_path / "app")
    try:
        assert container.extensions.coordinator is container.operations
    finally:
        container.close()


# 设备启动器显式注入 sidecar，正式默认布局与共享监管器保持不变。
def test_container_accepts_explicit_worker_runtime_without_starting_it(tmp_path):
    default = Container(tmp_path / "default")
    isolated = Container(
        tmp_path / "isolated", worker_runtime_root=tmp_path / "runtime"
    )
    try:
        assert default.extensions.runtime.root == (
            default.resource_locator.worker_runtime_dir.resolve()
        )
        assert isolated.extensions.runtime.root == (tmp_path / "runtime").resolve()
        assert isolated.extensions.executor.runtime is isolated.extensions.runtime
        assert isolated.extensions.list_plugins() == []
    finally:
        default.close()
        isolated.close()


def test_container_shutdown_reports_a_running_generic_service_task(tmp_path):
    container = Container(tmp_path / "app")
    started = threading.Event()

    def serve(context):
        started.set()
        context.wait_cancelled()

    task = container.operations.start(
        "plugin:synthetic.service:serve:00000000-0000-0000-0000-000000000001", serve
    )
    assert started.wait(1)

    report = container.close()

    assert task.task_id in report.cancelled
    assert report.inventory.threads == ()
    assert report.inventory.sockets == ()


def test_close_is_idempotent_and_continues_after_component_failure(tmp_path):
    events = []

    class BrokenHotkey:
        def unregister(self):
            events.append("hotkey")
            raise RuntimeError("expected")

    class Tray:
        def stop(self):
            events.append("tray")

    class WebUI:
        def stop(self):
            events.append("webui")

    container = Container(tmp_path / "app")
    original_close = container.db.close
    original_save = container.config.save

    def close_db():
        events.append("db")
        original_close()

    def save_config():
        events.append("config")
        original_save()

    container.db.close = close_db
    object.__setattr__(container.config, "save", save_config)
    with pytest.raises(ExceptionGroup):
        container.close(BrokenHotkey(), Tray(), WebUI())
    container.close(BrokenHotkey(), Tray(), WebUI())

    assert events == ["hotkey", "tray", "webui", "db", "config"]
    assert Path(container.config.config_dir / "config.json").exists()


def test_presentation_uses_the_supplied_container_without_global_factories(
    monkeypatch, tmp_path
):
    import ohmymeme.presentation.desktop.window_manager as webui_module

    first = Container(tmp_path / "first")
    second = Container(tmp_path / "second")
    monkeypatch.setattr(
        webui_module,
        "get_config",
        lambda: (_ for _ in ()).throw(AssertionError("global Config factory called")),
        raising=False,
    )
    monkeypatch.setattr(
        webui_module,
        "get_db",
        lambda: (_ for _ in ()).throw(AssertionError("global DB factory called")),
        raising=False,
    )
    try:
        first_ui = first.create_webui()
        second_ui = second.create_webui()

        assert first_ui._cfg is first.config
        assert first_ui._library is first.catalog
        assert not hasattr(first_ui, "_db")
        assert first_ui._api._catalog is first.catalog
        assert first_ui._settings_api._settings is first.settings
        assert second_ui._cfg is second.config
        assert second_ui._library is second.catalog
        assert not hasattr(second_ui, "_db")
        assert second_ui._api._catalog is second.catalog
        assert second_ui._settings_api._settings is second.settings
    finally:
        first.close()
        second.close()


def test_backup_service_shares_operation_coordinator_and_survives_close(tmp_path):
    # 备份任务由统一协调器排空，关闭后不留独立线程。
    container = Container(tmp_path / "backup-app")
    try:
        assert container.backups._operations is container.operations
        assert container.backups.directory == container.config.data_dir / "backups"
        assert container.backups.get_info()["ok"] is True
    finally:
        report = container.close()
        assert report.shutdown_blocked is False
