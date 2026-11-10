import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.application.sync.backends import SyncError
from ohmymeme.application.sync.cancellation import CancellationToken
from ohmymeme.application.sync.push import push
from ohmymeme.application.sync.pull import _remove_local_asset
from ohmymeme.application.sync.transfer import push_worker
from ohmymeme.core.assets import AssetPaths


def test_cancelled_transfer_reports_worker_done_without_opening_connection():
    # 起手取消也必须通知已登记的工作线程屏障。
    token = CancellationToken()
    token.cancel()
    context = SimpleNamespace(
        lease=Mock(spec=["assert_generation", "worker_done"]),
        backend_factory=Mock(),
        coordinator=Mock(spec=["validate_lease"]),
    )

    with pytest.raises(SyncError, match="取消"):
        push_worker(context, token, [], "/", None, {}, {})

    context.backend_factory.assert_not_called()
    context.lease.worker_done.assert_called_once_with()


@pytest.mark.parametrize(
    "mode", ["normal", "cancel", "connect_failure", "delete_cancel"]
)
def test_push_publishes_manifest_and_drains_all_workers(tmp_path, monkeypatch, mode):
    # 拆出的算法通过显式上下文执行，不借用模块级配置或状态。
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "asset.png").write_bytes(b"image")
    manifest = {
        "version": 5,
        "memes": [
            {
                "filename": "asset.png",
                "sha256": "a" * 64,
                "file_size": 5,
                "dir": "",
                "sort_order": 0,
            }
        ],
        "collections": [],
    }
    manifest["memes"].append(
        dict(manifest["memes"][0], filename="second.png", sort_order=1)
    )
    (cache / "second.png").write_bytes(b"image")
    (tmp_path / "meme-index.json").write_text(json.dumps(manifest))
    connections = []
    uploaded = []
    published = []
    token = CancellationToken()
    remote = (
        {
            name: dict(manifest["memes"][0], filename=name, sha256="b" * 64)
            for name in ("old1.png", "old2.png")
        }
        if mode == "delete_cancel"
        else {}
    )
    monkeypatch.setattr(
        "ohmymeme.application.sync.plan._fetch_remote_memes", lambda *_: remote
    )

    def backend_factory():
        # 每个工作线程拥有独立连接。
        backend = Mock()
        backend.file_exists.return_value = False
        if mode == "connect_failure" and len(connections) == 2:
            backend.connect.side_effect = SyncError("connect failed")

        def upload(path, key):
            # 记录实际发布内容，取消后只允许收敛已确认的远端变更。
            if key.endswith("meme-index.json"):
                published.append(json.loads(Path(path).read_text()))
            else:
                uploaded.append(Path(path).name)
                if mode == "cancel":
                    token.cancel()
            return True

        def delete(_key):
            # 第一项删除完成后取消，余项应保留在最终清单。
            token.cancel()
            return True

        backend.upload_file.side_effect = upload
        backend.delete_file.side_effect = delete
        connections.append(backend)
        return backend

    lease = Mock(
        spec=[
            "assert_generation",
            "start_workers",
            "worker_done",
            "wait_for_workers",
            "generation",
        ]
    )
    lease.generation = 0
    context = SimpleNamespace(
        config=SimpleNamespace(
            data_dir=tmp_path, cache_dir=cache, get=lambda key, default=None: default
        ),
        database=SimpleNamespace(
            get_all=lambda *_: [
                {"filename": entry["filename"], "rel_path": ""}
                for entry in manifest["memes"]
            ]
        ),
        token=token,
        status=Mock(),
        backend_factory=backend_factory,
        lease=lease,
        coordinator=Mock(spec=["assert_generation", "validate_lease"]),
        load_manifest=lambda: manifest,
        build_manifest=lambda: None,
    )

    if mode in {"cancel", "connect_failure"}:
        with pytest.raises(SyncError):
            push(context)
        assert published
        assert {entry["filename"] for entry in published[-1]["memes"]} == set(uploaded)
    else:
        result = push(context, delete_remote=mode == "delete_cancel")
        assert result["uploaded"] == 2
        assert result["committed"] is True
        if mode == "delete_cancel":
            assert result["deleted"] == 1
            assert result["removal_interrupted"] is True
            assert {entry["filename"] for entry in published[-1]["memes"]} == {
                "asset.png",
                "second.png",
                "old2.png",
            }
    assert lease.worker_done.call_count == 2
    assert all(connection.close.call_count == 1 for connection in connections)


def test_local_removal_restores_file_when_database_delete_fails(tmp_path):
    # 原图与目录均在数据库失败时保留，不留下换出的备份。
    assets = AssetPaths(tmp_path / "data", tmp_path / "cache")
    assets.cache_dir.mkdir()
    original = assets.cache_dir / "local.png"
    original.write_bytes(b"original")
    database = Mock()
    database.get_by_filename.return_value = {"id": 1, "rel_path": ""}
    database.delete_meme.side_effect = RuntimeError("database failed")

    with pytest.raises(RuntimeError, match="database failed"):
        _remove_local_asset(database, assets, "local.png")

    assert original.read_bytes() == b"original"
    assert not list(assets.cache_dir.glob(".pull-remove-*.bak"))


def test_connect_failure_closes_connection_before_worker_done():
    # 连接失败仍先关闭当前连接，再报告屏障完成。
    events = []
    backend = Mock()
    backend.connect.side_effect = SyncError("connect failed")
    backend.close.side_effect = lambda: events.append("closed")
    lease = Mock(spec=["assert_generation", "worker_done"])
    lease.worker_done.side_effect = lambda: events.append("drained")
    context = SimpleNamespace(
        lease=lease,
        backend_factory=lambda: backend,
        coordinator=Mock(spec=["validate_lease"]),
    )

    with pytest.raises(SyncError, match="connect failed"):
        push_worker(context, CancellationToken(), [], "/", None, {}, {})

    assert events == ["closed", "drained"]


def test_connection_close_failure_still_reports_worker_done():
    # 关闭异常不跳过 worker_done，上层仍能等待整批线程退出。
    backend = Mock()
    backend.close.side_effect = SyncError("close failed")
    context = SimpleNamespace(
        lease=Mock(spec=["assert_generation", "worker_done"]),
        backend_factory=lambda: backend,
        coordinator=Mock(spec=["validate_lease"]),
    )

    with pytest.raises(SyncError, match="close failed"):
        push_worker(context, CancellationToken(), [], "/", None, {}, {})

    context.lease.worker_done.assert_called_once_with()
