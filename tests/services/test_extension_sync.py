import hashlib
import io
import json
import os
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.pull_commit import PullCommitService
from ohmymeme.application.library.errors import RemoteMutationBusyError
from ohmymeme.application.library.transactions import LibraryWriteGate
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.application.plugin.host import ExtensionHost, _AuthorizedServiceHandle
from ohmymeme.application.plugin.sessions import ServiceSession
from ohmymeme.application.sync import plan, service
from ohmymeme.application.sync.backends import (
    ObjectStoreBackend,
    SyncError,
    connection,
    get_backend,
)
from ohmymeme.domain import TaskKind, TaskState
from ohmymeme.domain.sync_targets import sync_policy
from ohmymeme.ports.pull_commit import PullCommitError, metadata_matches


# 清单 fixture 使用真实哈希，但不导入图片、数据库或插件。
def manifest(files):
    return {
        "version": 5,
        "memes": [
            {
                "filename": name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "file_size": len(data),
                "sort_order": index,
                "dir": "",
            }
            for index, (name, data) in enumerate(files.items())
        ],
        "collections": [],
    }


class FakeSession:
    # 假会话只读写临时字节，不创建 socket 或进程。
    def __init__(self, owner):
        self.owner = owner
        self.remote = getattr(owner, "remote", owner.host.remote)
        self.closed = False
        self.calls = []

    # 记录真实算法传入的字典协议与线程上下文。
    def call(self, method, arguments=None, timeout=60):
        assert not self.closed
        arguments = arguments or {}
        host = self.owner.host
        runtime = service._runtime()
        self.calls.append((method, arguments, timeout))
        host.calls.append((self, method, arguments, runtime))
        if host.on_call is not None:
            override = host.on_call(self, method, arguments)
            if override is not NotImplemented:
                return override
        if method == "upload_file":
            if host.barrier is not None and arguments["key"].startswith("/memes/"):
                host.barrier.wait(timeout=3)
            staged = self.owner.scope.workspace / arguments["path"]
            data = staged.read_bytes()
            host.staged.append((arguments["path"], data))
            with host.lock:
                self.remote[arguments["key"]] = data
            return True
        if method == "download_file":
            with host.lock:
                data = self.remote.get(arguments["key"])
            if data is None:
                return False
            (self.owner.scope.workspace / arguments["path"]).write_bytes(data)
            return True
        if method == "file_exists":
            return arguments["key"] in self.remote
        if method == "delete_file":
            with host.lock:
                return self.remote.pop(arguments["key"], None) is not None
        if method == "list_files":
            prefix = arguments["prefix"].rstrip("/") + "/"
            return [key[len(prefix) :] for key in self.remote if key.startswith(prefix)]
        assert method in (
            "connect",
            "test_connection",
            "clear_directory_cache",
            "ensure_remote_dir",
        )
        return True

    # 模拟可用的有界收尾上传。
    def finish_upload(self, arguments, deadline):
        return self.call("upload_file", arguments)

    # owner 关闭会排空所有假会话。
    def close(self):
        self.closed = True


class FakeOwner:
    # 假进程租约真实登记到 OperationContext，但没有 OS 进程。
    def __init__(self, host, operation):
        self.host = host
        self.remote = host.remote
        self.operation = operation
        self.sessions = []
        self.closed = False
        workspace = host.directory / ("owner-%d" % len(host.owners))
        workspace.mkdir()
        self.scope = SimpleNamespace(workspace=workspace, revision="v1", generation=0, settings=dict(host.settings))
        self.lease = Mock()
        self.lease.poll.return_value = None
        self.lease.release.side_effect = lambda: setattr(
            self.lease.poll, "return_value", 0
        )
        operation.register_process(self.lease)
        operation.register_temp(self.lease.release)
        operation.register_temp(lambda: shutil.rmtree(workspace, ignore_errors=True))

    # 单 owner 内每次 open 都返回独立连接。
    def open(self, arguments=None):
        session = FakeSession(self)
        session.arguments = arguments
        self.sessions.append(session)
        return session

    # 资源清理顺序由测试检查，不调用任何真实进程接口。
    def close(self):
        for session in self.sessions:
            session.close()
        self.lease.release()
        shutil.rmtree(self.scope.workspace, ignore_errors=True)
        self.closed = True

    # 模拟公共 owner context。
    def __enter__(self):
        return self

    # 异常路径也必须结束 owner。
    def __exit__(self, *_args):
        self.close()


class FakeHost:
    # 任意新插件/服务 ID，不提供 SDK1 或专用配置接口。
    def __init__(self, directory):
        self.directory = directory
        self.coordinator = OperationCoordinator()
        self.owners = []
        self.references = []
        self.calls = []
        self.staged = []
        self.remote = {}
        self.remotes = {}
        self.on_call = None
        self.barrier = None
        self.lock = threading.Lock()
        self.settings = {"prefix": "one"}
        self.enabled = {"unknown.vendor", "another.plugin"}

    # 可用服务由当前插件资格决定。
    def status(self, plugin_id):
        return {
            "can_use": plugin_id in self.enabled,
            "descriptor": {
                "services": [
                    dict(id="arbitrary.store", protocol="object-store", version=1)
                ]
            },
        }

    def object_stores(self):
        # 故意按逆序投影，验证启动次序独立于目录枚举。
        return [
            {
                "plugin_id": plugin_id,
                "service_id": "arbitrary.store",
                "can_use": plugin_id in self.enabled,
            }
            for plugin_id in sorted(self.enabled | {"disabled.plugin"}, reverse=True)
        ]

    # 每个网络操作建立一个 owner；传输线程不得再向协调器准入。
    def resolve_connection(self):
        # 未配置的合成测试没有可迁移旧档，不回退其他服务。
        return {}

    # 每个网络操作建立一个 owner；传输线程不得再向协调器准入。
    def service_owner(self, plugin_id, service_id, operation, *, migrate=True):
        self.references.append((plugin_id, service_id))
        assert service_id == "arbitrary.store"
        owner = FakeOwner(self, operation)
        owner.remote = self.remotes.get(plugin_id, self.remote)
        self.owners.append(owner)
        return owner


@pytest.fixture
# 算法使用真实协调器，文件/连接/数据库均为独立临时 fixture 或 mock。
def harness(tmp_path, monkeypatch):
    data = tmp_path / "host-data"
    cache = data / "persistent-cache"
    cache.mkdir(parents=True)
    values = {
        "sync_connection": {
            "plugin_id": "unknown.vendor",
            "service_id": "arbitrary.store",
            "arguments": {"opaque": "value"},
        },
        "sync_threads": 2,
    }
    cfg = SimpleNamespace(data_dir=data, cache_dir=cache, get=values.get)
    db = Mock()
    db.get_all.return_value = []
    db.get_by_filename.return_value = None

    # manifest 发布只写本 fixture 的 JSON。
    def write(document):
        (data / plan.REMOTE_INDEX).write_text(json.dumps(document), encoding="utf-8")

    write(manifest({}))
    mutations = LibraryWriteGate(data)
    host = FakeHost(data)
    commit = Mock(assert_ready=Mock())
    commit.removal_plan.side_effect = lambda _database, names: {name: {} for name in names}
    sync = service.SyncService(cfg, db, Mock(), write, mutations, commit, lambda name, directory: cache / directory / name)
    sync._pull_commit.replacement_plan.return_value = {"shared.png": (("shared.png", "", (0, 0, 0, 0, 0)), None)}
    sync.bind_extensions(host)
    yield SimpleNamespace(
        sync=sync,
        cfg=cfg,
        values=values,
        host=host,
        db=db,
        mutations=mutations,
        write=write,
    )
    host.coordinator.shutdown(timeout=2, child_grace=0)
    mutations.close()


# 写入本地数据与清单，不执行图片导入或数据库算法。
def local_files(harness, files):
    for name, data in files.items():
        (harness.cfg.cache_dir / name).write_bytes(data)
    harness.write(manifest(files))


# 每轮结束后等待线程、会话、假进程和 workspace 全部排空。
def assert_drained(harness):
    host = harness.host
    assert all(owner.closed for owner in host.owners)
    for owner in host.owners:
        assert not owner.scope.workspace.exists()
        assert all(session.closed for session in owner.sessions)
        key = owner.operation._record.kind
        snapshot = host.coordinator.query(key)
        assert not snapshot.inventory.threads
        assert not snapshot.inventory.processes
        assert not snapshot.inventory.temporary
        assert snapshot.inventory.database_leases == 0
        assert snapshot.inventory.config_leases == 0


@pytest.mark.parametrize("version", [2, 3, 4])
def test_upload_migration_backs_up_exact_preview_before_publish(harness, version):
    local_files(harness, {"local.png": b"one"})
    old = manifest({"b.png": b"two", "a.png": b"three"})
    old["version"] = version
    for entry in old["memes"]:
        entry.pop("dir")
        if version < 4:
            entry.pop("sort_order")
    group = {"name": "cats", "filenames": ["b.png", "a.png"]}
    old["collections"] = [group] if version == 2 else [
        {"name": "pets", "filenames": [], "children": [group]}
    ]
    key = "/" + plan.REMOTE_INDEX
    original = json.dumps(old).encode()
    harness.host.remote[key] = original
    backups = harness.cfg.data_dir / "sync-index-backups"
    preview = harness.sync.preview("push", False)
    assert preview["migration_version"] == version
    assert not backups.exists()
    harness.host.remote[key] = original + b" "
    assert harness.sync.push(False, approval=preview["approval"])["outcome"] == "failed"
    assert not backups.exists()
    harness.host.remote[key] = original
    result = harness.sync.push(False, approval=preview["approval"])
    assert result["committed"], result
    assert [file.read_bytes() for file in backups.iterdir()] == [original]
    published = json.loads(harness.host.remote[key])
    assert published["version"] == 5
    assert [item["filename"] for item in published["memes"]] == ["local.png", "b.png", "a.png"]
    assert published["memes"][1]["dir"] == ("cats" if version == 2 else "pets/cats")
    assert published["collections"][0]["name"] == old["collections"][0]["name"]


def test_migration_backup_failure_prevents_all_uploads(harness):
    local_files(harness, {"local.png": b"one"})
    key = "/" + plan.REMOTE_INDEX
    harness.host.remote[key] = b'{"version":3,"memes":[]}'
    preview = harness.sync.preview("push", False)
    (harness.cfg.data_dir / "sync-index-backups").touch()
    result = harness.sync.push(False, approval=preview["approval"])
    assert result["outcome"] == "failed"
    assert "备份" in result["error"]
    assert not {method for _, method, _, _ in harness.host.calls} & {"upload_file", "delete_file", "ensure_remote_dir"}


@pytest.mark.parametrize("overwrite", [False, True])
def test_failed_migration_updates_index_only_for_confirmed_overwrites(harness, overwrite):
    local_files(harness, {"one.png": b"one", "two.png": b"two"})
    key = "/" + plan.REMOTE_INDEX
    old = manifest({"one.png": b"old"} if overwrite else {})
    old["version"] = 3
    if overwrite:
        harness.host.remote["/memes/one.png"] = b"old"
    original = json.dumps(old).encode()
    harness.host.remote[key] = original
    preview = harness.sync.preview("push", False)

    # 第一张上传成功，第二张失败。
    def fail_second(_session, method, arguments):
        if method == "upload_file" and arguments["key"] == "/memes/two.png":
            return False
        return NotImplemented

    harness.host.on_call = fail_second
    result = harness.sync.push(False, approval=preview["approval"])
    assert result["errors"]
    assert harness.host.remote["/memes/one.png"] == b"one"
    if overwrite:
        published = json.loads(harness.host.remote[key])
        assert [row["sha256"] for row in published["memes"]] == [hashlib.sha256(b"one").hexdigest()]
    else:
        assert harness.host.remote[key] == original


def test_v5_to_v6_upload_migration_requires_preview_backs_up_and_preserves_kept(
    harness,
):
    for name, content in (
        ("1.png", b"one"),
        ("2.png", b"two"),
        ("3.png", b"three"),
        ("4.png", b"four"),
        ("5.png", b"five"),
    ):
        (harness.cfg.cache_dir / name).write_bytes(content)
    local = {
        "version": 6,
        "memes": [
            {
                "filename": name,
                "name": name[:-4],
                "sha256": hashlib.sha256(content).hexdigest(),
                "file_size": len(content),
                "mtime": "",
                "sort_order": index,
                "dir": "TG/pack-a" if index < 3 else "TG/pack-b",
            }
            for index, (name, content) in enumerate(
                (
                    ("1.png", b"one"),
                    ("2.png", b"two"),
                    ("3.png", b"three"),
                    ("4.png", b"four"),
                    ("5.png", b"five"),
                )
            )
        ],
        "collections": [
            {
                "name": "TG",
                "filenames": [],
                "children": [
                    {"name": "pack-a", "filenames": ["1.png", "2.png", "3.png"]},
                    {"name": "pack-b", "filenames": ["4.png", "3.png", "5.png"]},
                ],
            }
        ],
    }
    harness.write(local)
    remote = {
        "version": 5,
        "memes": [
            {
                "filename": "remote-only.png",
                "name": "remote-only",
                "sha256": hashlib.sha256(b"remote").hexdigest(),
                "file_size": 6,
                "mtime": "",
                "sort_order": 0,
                "dir": "TG/pack-b",
            }
        ],
        "collections": [
            {
                "name": "TG",
                "filenames": [],
                "children": [{"name": "pack-b", "filenames": ["remote-only.png"]}],
            }
        ],
    }
    key = "/" + plan.REMOTE_INDEX
    original = json.dumps(remote).encode("utf-8")
    harness.host.remote[key] = original
    backups = harness.cfg.data_dir / "sync-index-backups"

    with pytest.raises(SyncError, match="确认升级"):
        harness.sync.push(False)
    assert not backups.exists()

    preview = harness.sync.preview("push", False)
    assert preview["migration_version"] == 5
    assert preview["target_version"] == 6
    assert not backups.exists()

    harness.host.remote[key] = original + b" "
    assert harness.sync.push(False, approval=preview["approval"])["outcome"] == "failed"
    assert not backups.exists()

    harness.host.remote[key] = original
    result = harness.sync.push(False, approval=preview["approval"])
    assert result["committed"], result
    backup_files = list(backups.iterdir())
    assert len(backup_files) == 1
    assert backup_files[0].name.startswith("v5-")
    assert backup_files[0].read_bytes() == original
    published = json.loads(harness.host.remote[key])
    assert published["version"] == 6
    assert [m["filename"] for m in published["memes"]] == [
        "1.png",
        "2.png",
        "3.png",
        "4.png",
        "5.png",
        "remote-only.png",
    ]
    assert published["collections"] == [
        {
            "name": "TG",
            "filenames": [],
            "children": [
                {"name": "pack-a", "filenames": ["1.png", "2.png", "3.png"]},
                {
                    "name": "pack-b",
                    "filenames": ["4.png", "3.png", "5.png", "remote-only.png"],
                },
            ],
        }
    ]
    assert_drained(harness)


def test_v5_to_v6_migration_backup_failure_blocks_uploads(harness):
    local_files(harness, {"root.png": b"one"})
    harness.write(
        {
            "version": 6,
            "memes": [
                {
                    "filename": "root.png",
                    "name": "root",
                    "sha256": hashlib.sha256(b"one").hexdigest(),
                    "file_size": 3,
                    "mtime": "",
                    "sort_order": 0,
                    "dir": "",
                }
            ],
            "collections": [{"name": "pack-a", "filenames": ["root.png"]}],
        }
    )
    key = "/" + plan.REMOTE_INDEX
    harness.host.remote[key] = json.dumps(manifest({})).encode("utf-8")
    preview = harness.sync.preview("push", False)
    assert preview["migration_version"] == 5
    (harness.cfg.data_dir / "sync-index-backups").touch()
    result = harness.sync.push(False, approval=preview["approval"])
    assert result["outcome"] == "failed"
    assert "备份" in result["error"]
    assert not {method for _, method, _, _ in harness.host.calls} & {
        "upload_file",
        "delete_file",
        "ensure_remote_dir",
    }


@pytest.mark.parametrize("overwrite", [False, True])
def test_failed_v5_to_v6_migration_updates_index_only_on_confirmed_overwrite(
    harness, overwrite
):
    for name, content in (("one.png", b"one"), ("two.png", b"two")):
        (harness.cfg.cache_dir / name).write_bytes(content)
    harness.write(
        {
            "version": 6,
            "memes": [
                {
                    "filename": "one.png",
                    "name": "one",
                    "sha256": hashlib.sha256(b"one").hexdigest(),
                    "file_size": 3,
                    "mtime": "",
                    "sort_order": 0,
                    "dir": "pack-a",
                },
                {
                    "filename": "two.png",
                    "name": "two",
                    "sha256": hashlib.sha256(b"two").hexdigest(),
                    "file_size": 3,
                    "mtime": "",
                    "sort_order": 1,
                    "dir": "pack-b",
                },
            ],
            "collections": [
                {"name": "pack-a", "filenames": ["one.png"]},
                {"name": "pack-b", "filenames": ["one.png", "two.png"]},
            ],
        }
    )
    key = "/" + plan.REMOTE_INDEX
    old = manifest({"one.png": b"old"} if overwrite else {})
    if overwrite:
        old["memes"][0]["dir"] = "pack-a"
        old["collections"] = [{"name": "pack-a", "filenames": ["one.png"]}]
        harness.host.remote["/memes/one.png"] = b"old"
    original = json.dumps(old).encode("utf-8")
    harness.host.remote[key] = original
    preview = harness.sync.preview("push", False)
    assert preview["migration_version"] == 5
    assert preview["target_version"] == 6

    def fail_second(_session, method, arguments):
        if method == "upload_file" and arguments["key"] == "/memes/two.png":
            return False
        return NotImplemented

    harness.host.on_call = fail_second
    result = harness.sync.push(False, approval=preview["approval"])
    assert result["errors"]
    assert harness.host.remote["/memes/one.png"] == b"one"
    if overwrite:
        published = json.loads(harness.host.remote[key])
        assert published["version"] == 6
        assert [row["sha256"] for row in published["memes"]] == [
            hashlib.sha256(b"one").hexdigest()
        ]
        assert published["collections"] == [
            {"name": "pack-a", "filenames": ["one.png"]},
            {"name": "pack-b", "filenames": ["one.png"]},
        ]
    else:
        assert harness.host.remote[key] == original


def test_push_downgrades_v6_remote_to_v5_when_shared_relations_removed(harness):
    (harness.cfg.cache_dir / "3.png").write_bytes(b"three")
    single_local = {
        "version": 5,
        "memes": [
            {
                "filename": "3.png",
                "name": "3",
                "sha256": hashlib.sha256(b"three").hexdigest(),
                "file_size": 5,
                "mtime": "",
                "sort_order": 0,
                "dir": "pack-b",
            }
        ],
        "collections": [{"name": "pack-b", "filenames": ["3.png"]}],
    }
    harness.write(single_local)
    remote_v6 = {
        "version": 6,
        "memes": [
            {
                "filename": "3.png",
                "name": "3",
                "sha256": hashlib.sha256(b"three").hexdigest(),
                "file_size": 5,
                "mtime": "",
                "sort_order": 0,
                "dir": "pack-a",
            }
        ],
        "collections": [
            {"name": "pack-a", "filenames": ["3.png"]},
            {"name": "pack-b", "filenames": ["3.png"]},
        ],
    }
    key = "/" + plan.REMOTE_INDEX
    harness.host.remote[key] = json.dumps(remote_v6).encode("utf-8")
    harness.host.remote["/memes/3.png"] = b"three"

    preview = harness.sync.preview("push", True)
    assert "migration_version" not in preview
    result = harness.sync.push(True, approval=preview["approval"])
    assert result["committed"]
    published = json.loads(harness.host.remote[key])
    assert published["version"] == 5
    assert published["collections"] == [{"name": "pack-b", "filenames": ["3.png"]}]
    assert_drained(harness)


def test_directional_preview_binds_option_and_both_manifests(harness):
    local_files(harness, {"local.png": b"one", "shared.png": b"local content"})
    remote = {"cloud.png": b"two", "shared.png": b"remote content"}
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(manifest(remote)).encode()
    index_path = harness.cfg.data_dir / plan.REMOTE_INDEX
    original = index_path.read_bytes()
    events = Mock(database=harness.db)
    harness.sync.bind_events(events)
    up = harness.sync.preview("push", True)
    down = harness.sync.preview("pull", True)
    assert (up["direction"], up["delete_count"], up["replace_count"]) == ("push", 1, 1)
    assert (down["direction"], down["delete_count"], down["replace_count"]) == ("pull", 1, 1)
    assert up["target"] == "unknown.vendor / arbitrary.store"
    assert index_path.read_bytes() == original
    assert harness.sync.push(False, approval=up["approval"])["outcome"] == "failed"
    assert harness.sync.pull(True, approval=up["approval"])["outcome"] == "failed"
    original_cache = harness.cfg.cache_dir
    harness.cfg.cache_dir = original_cache / "other"
    assert harness.sync.pull(True, approval=down["approval"])["outcome"] == "failed"
    harness.cfg.cache_dir = original_cache
    next_index = manifest(remote)
    next_index["memes"][0]["name"] = "changed metadata"
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(next_index).encode()
    assert harness.sync.push(True, approval=up["approval"])["outcome"] == "failed"
    assert harness.sync.pull(True, approval=down["approval"])["outcome"] == "failed"
    assert not {method for _, method, _, _ in harness.host.calls} & {"upload_file", "delete_file", "ensure_remote_dir"}
    harness.sync._pull_commit.commit.assert_not_called()
    events.begin_sync.assert_not_called()
    events.finish_sync.assert_not_called()
    assert index_path.read_bytes() == original


def test_explicit_target_uses_its_arguments_and_approval(harness):
    original = harness.values["sync_connection"]
    target = '["another.plugin","arbitrary.store"]'
    other = {**original, "plugin_id": "another.plugin", "arguments": {"opaque": "other"}}
    harness.values["sync_targets"] = [original, other]
    local_files(harness, {"local.png": b"one"})

    preview = harness.sync.preview("push", False, target=target)
    assert preview["target"] == "another.plugin / arbitrary.store"
    failed = harness.sync.push(False, approval=preview["approval"])
    assert failed["outcome"] == "failed"
    assert not harness.host.remote

    result = harness.sync.push(False, approval=preview["approval"], target=target)
    assert result["uploaded"] == 1
    assert harness.host.references == [
        ("another.plugin", "arbitrary.store"),
        ("unknown.vendor", "arbitrary.store"),
        ("another.plugin", "arbitrary.store"),
    ]
    assert all(
        session.arguments == other["arguments"]
        for index in (0, 2)
        for session in harness.host.owners[index].sessions
    )
    assert harness.values["sync_connection"] is original
    assert_drained(harness)


@pytest.mark.parametrize(
    "target",
    [
        "",
        "invalid",
        '["unknown.vendor"]',
        '["unknown.vendor",3]',
        '["UNKNOWN.vendor","arbitrary.store"]',
        '["unknown.vendor","different.store"]',
        '["unknown.vendor","arbitrary.store"]',
    ],
)
def test_explicit_target_rejects_invalid_or_disabled_selection_before_owner(
    harness, target
):
    if target == '["unknown.vendor","arbitrary.store"]':
        harness.host.enabled.clear()
    with pytest.raises(SyncError, match="同步目标"):
        harness.sync.preview("push", False, target=target)
    assert not harness.host.owners


@pytest.mark.parametrize("change", ["disabled", "arguments", "malformed"])
def test_explicit_target_rechecked_after_owner_is_acquired(harness, monkeypatch, change):
    target = '["unknown.vendor","arbitrary.store"]'
    reference = harness.values["sync_connection"]
    harness.values["sync_targets"] = [reference]
    harness.values["sync_connection"] = {}
    local_files(harness, {"local.png": b"one"})
    preview = harness.sync.preview("push", False, target=target)
    service_owner = harness.host.service_owner

    def change_target(*args, **kwargs):
        owner = service_owner(*args, **kwargs)
        if change == "disabled":
            harness.host.enabled.clear()
        elif change == "arguments":
            reference["arguments"]["opaque"] = "changed"
        else:
            harness.values["sync_targets"] = [reference, reference]
        return owner

    monkeypatch.setattr(harness.host, "service_owner", change_target)
    result = harness.sync.push(False, approval=preview["approval"], target=target)
    assert result["outcome"] == "failed"
    assert "对象存储连接已变化" in result["error"]
    assert not harness.host.owners[-1].sessions
    assert_drained(harness)


def set_policy(harness, plugin_id, **overrides):
    # 使用与生产策略读取一致的服务配置结构。
    policy = sync_policy({}, plugin_id, "arbitrary.store") | overrides
    harness.values.setdefault("sync_policies", {}).setdefault(plugin_id, {})[
        "arbitrary.store"
    ] = policy
    return policy


def test_automatic_index_and_pull_share_one_selected_owner(harness):
    original = harness.values["sync_connection"]
    other = {
        **original,
        "plugin_id": "another.plugin",
        "arguments": {"opaque": "other"},
    }
    harness.values["sync_targets"] = [original, other]
    set_policy(
        harness, "unknown.vendor", sync_auto_fetch_index=True, sync_auto_sync=True
    )
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(
        manifest({"cloud.png": b"one"})
    ).encode()
    harness.sync._pull_commit.commit.return_value = {
        "skipped": [],
        "cleanup_pending": False,
    }

    def change_default(_session, method, arguments):
        if method == "download_file" and arguments["key"] == "/" + plan.REMOTE_INDEX:
            harness.values["sync_connection"] = other
        return NotImplemented

    harness.host.on_call = change_default
    outcome = harness.sync.automatic()
    assert outcome == {
        "fetched": True,
        "synced": True,
        "error": "",
        "results": [
            {
                "plugin_id": "unknown.vendor",
                "service_id": "arbitrary.store",
                "fetched": True,
                "synced": True,
                "error": "",
            }
        ],
    }
    assert harness.host.references == [("unknown.vendor", "arbitrary.store")]
    assert len(harness.host.owners[0].sessions) == 2
    assert all(
        session.arguments == original["arguments"]
        for session in harness.host.owners[0].sessions
    )
    assert harness.values["sync_connection"] is other
    assert_drained(harness)


def test_manual_sync_needs_only_enabled_plugin_and_no_default(harness):
    harness.values.update(
        sync_connection={}, sync_targets=[], sync_inactive_targets=[{"invalid": True}]
    )
    local_files(harness, {"local.png": b"one"})
    target = '["another.plugin","arbitrary.store"]'
    preview = harness.sync.preview("push", False, target=target)
    assert preview["target"] == "another.plugin / arbitrary.store"
    assert harness.host.owners[0].sessions[0].arguments == {}
    assert harness.values["sync_connection"] == {}
    assert harness.sync.automatic()["results"] == []
    assert len(harness.host.owners) == 1


def test_manual_push_uses_target_policy_and_rechecks_it(harness):
    target = '["another.plugin","arbitrary.store"]'
    policy = set_policy(
        harness, "another.plugin", sync_threads=1, sync_delete_remote=True
    )
    local_files(harness, {"one.png": b"one", "two.png": b"two"})
    host = harness.host
    host.remote["/memes/obsolete.png"] = b"old"
    host.remote["/" + plan.REMOTE_INDEX] = json.dumps(
        manifest({"obsolete.png": b"old"})
    ).encode()

    preview = harness.sync.preview("push", target=target)
    assert preview["delete_count"] == 1
    policy["sync_threads"] = 2
    rejected = harness.sync.push(approval=preview["approval"], target=target)
    assert "重新预览" in rejected["error"]
    assert "/memes/obsolete.png" in host.remote
    assert not host.staged

    policy["sync_threads"] = 1
    result = harness.sync.push(approval=preview["approval"], target=target)
    assert (result["uploaded"], result["deleted"]) == (2, 1)
    assert len(host.owners[-1].sessions) == 2
    assert_drained(harness)


def test_maintenance_target_binds_orphan_approval_and_remote(harness):
    target = '["another.plugin","arbitrary.store"]'
    index = json.dumps(manifest({})).encode()
    harness.host.remote.update(
        {"/" + plan.REMOTE_INDEX: index, "/memes/stray.png": b"default"}
    )
    other = harness.host.remotes["another.plugin"] = dict(harness.host.remote)
    scan = harness.sync.cleanup_remote_orphans(target=target)
    assert scan["orphans"] == ["stray.png"]
    assert not harness.sync.cleanup_remote_orphans(True, scan["approval"])["ok"]
    assert harness.sync.download_index(read_only=True, target=target) == manifest({})
    assert harness.sync.sync_test(target=target) == "ok"
    assert (
        harness.sync.cleanup_remote_orphans(True, scan["approval"], target)["removed"]
        == 1
    )
    assert harness.sync.delete_all_remote(target=target)["ok"]
    assert not other
    assert harness.host.remote["/memes/stray.png"] == b"default"
    assert_drained(harness)


def set_remote(harness, plugin_id, files):
    # 给每个服务独立的索引和对象。
    remote = {f"/memes/{name}": data for name, data in files.items()}
    remote["/" + plan.REMOTE_INDEX] = json.dumps(manifest(files)).encode()
    harness.host.remotes[plugin_id] = remote


def png(color):
    # 经过真实提交适配器的测试用最小有效图片。
    with io.BytesIO() as output:
        Image.new("RGB", (2, 2), color).save(output, "PNG")
        return output.getvalue()


@pytest.mark.parametrize("conflict", ["indexed", "unindexed", "appears_during_staging"])
def test_automatic_serial_downloads_isolate_conflicts_and_keep_local_files(
    harness, conflict
):
    first, second, last = "another.plugin", "middle.plugin", "unknown.vendor"
    harness.host.enabled.add(second)
    harness.values["sync_connection"] = {}
    for plugin_id in (first, second, last, "disabled.plugin"):
        set_policy(harness, plugin_id, sync_auto_sync=True, sync_auto_remove_local=True)
    local = {"local.png": png("orange"), "same.png": png("black")}
    local_files(harness, local)
    first_image = png("red")
    set_remote(
        harness, first, {"shared.png": first_image, "same.png": local["same.png"]}
    )
    conflict_name = "shared.png" if conflict == "indexed" else "unindexed.png"
    conflicting_image = png("blue")
    set_remote(
        harness,
        second,
        {"skip.png": conflicting_image, conflict_name: conflicting_image},
    )
    set_remote(harness, last, {"last.png": png("green")})
    cache = harness.cfg.cache_dir
    existing = cache / conflict_name
    if conflict == "unindexed":
        existing.write_bytes(first_image)

    # 模拟真实发布对所有已提交条目重建索引，测试提交服务实际写入的图片。
    def publish(projection):
        local.update(
            {
                meme.filename: (cache / meme.filename).read_bytes()
                for meme in projection.memes
            }
        )
        harness.write(manifest(local))

    def on_call(session, method, arguments):
        if conflict == "appears_during_staging" and (
            session.owner.remote is harness.host.remotes[second]
            and method == "download_file"
            and arguments["key"] == "/memes/skip.png"
        ):
            existing.write_bytes(first_image)
        return NotImplemented

    harness.host.on_call = on_call
    harness.sync._pull_commit = PullCommitService(
        AssetPaths(harness.cfg.data_dir, cache), Mock(), publish, Mock()
    )
    outcome = harness.sync.automatic()
    assert [row["plugin_id"] for row in outcome["results"]] == [first, second, last]
    assert [row["synced"] for row in outcome["results"]] == [True, False, True]
    assert outcome["synced"] and not outcome["fetched"]
    expected = {
        "indexed": "同名文件内容不同",
        "unindexed": "会覆盖已有文件",
        "appears_during_staging": "下载目标已变化",
    }[conflict]
    assert expected in outcome["results"][1]["error"]
    assert second in outcome["error"]
    assert existing.read_bytes() == first_image
    assert (cache / "shared.png").read_bytes() == first_image
    assert (cache / "same.png").read_bytes() == local["same.png"]
    assert (cache / "local.png").read_bytes() == local["local.png"]
    assert (cache / "last.png").read_bytes() == local["last.png"]
    assert not (cache / "skip.png").exists()
    assert not list(cache.glob(".pull-stage-*"))
    assert_drained(harness)


@pytest.mark.parametrize("auto_remove", [False, True])
def test_only_single_automatic_download_may_remove_local(harness, auto_remove):
    set_policy(harness, "another.plugin", sync_auto_fetch_index=True)
    set_policy(
        harness,
        "unknown.vendor",
        sync_auto_sync=True,
        sync_auto_remove_local=auto_remove,
        sync_remove_local=True,
    )
    local_files(harness, {"old.png": b"local"})
    set_remote(harness, "another.plugin", {})
    set_remote(harness, "unknown.vendor", {})
    commit = harness.sync._pull_commit
    commit.commit.return_value = {"skipped": [], "cleanup_pending": False}
    commit.remove_local.return_value = True
    outcome = harness.sync.automatic()
    assert outcome["fetched"] and not outcome["error"]
    assert outcome["results"][0]["fetched"]
    assert bool(commit.remove_local.call_count) is auto_remove
    if auto_remove:
        commit.remove_local.assert_called_once_with(harness.db, "old.png", expected={})
    assert_drained(harness)


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "content",
        "invalid_hash",
        "row_dir",
        "file",
        "id",
        "path",
        "after_commit",
        "none",
    ],
)
def test_confirmed_pull_only_removes_the_previewed_local_file(harness, change):
    document = manifest({"local.png": b"original"})
    document["memes"][0]["dir"] = "album"
    if change == "invalid_hash":
        document["memes"][0]["sha256"] = ""
    harness.write(document)
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(manifest({})).encode()
    row = {
        "id": 1,
        "filename": "local.png",
        "rel_path": "" if change == "row_dir" else "album",
        "file_hash": hashlib.sha256(b"original").hexdigest(),
    }
    harness.db.get_by_filename.side_effect = lambda _filename: row or None
    harness.db.get_by_id.side_effect = lambda identifier: (
        row if row.get("id") == identifier else None
    )

    def delete_local_row(*identity):
        assert identity == (row["id"], row["filename"], row["file_hash"], row["rel_path"])
        row.clear()
        return True

    harness.db.delete_pull_meme.side_effect = delete_local_row
    assets = AssetPaths(harness.cfg.data_dir, harness.cfg.cache_dir)
    decoy = assets.cache_dir / "local.png"
    decoy.write_bytes(b"decoy")
    target = assets.cache_dir / "album" / "local.png"
    target.parent.mkdir()
    if change != "missing":
        target.write_bytes(b"replaced" if change == "content" else b"original")

    def replace_local():
        # 替换文件但保留原索引、文件长度和 mtime。
        stamp = target.stat()
        replacement = target.with_suffix(".tmp")
        replacement.write_bytes(b"replaced")
        os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        replacement.replace(target)

    def write_remote_manifest(projection):
        harness.write(projection.to_data())
        if change == "after_commit":
            replace_local()

    commit = PullCommitService(
        assets,
        Mock(),
        write_remote_manifest,
        Mock(),
        lambda record: metadata_matches(harness.db, record),
    )
    harness.sync._pull_commit = commit
    blocked = {
        "missing": "索引位置已变化",
        "content": "内容与索引不一致",
        "invalid_hash": "缺少有效 SHA-256",
        "row_dir": "图库记录与索引不一致",
    }
    if change in blocked:
        with pytest.raises(SyncError, match=blocked[change]):
            harness.sync.preview("pull", True)
        with pytest.raises(SyncError, match=blocked[change]):
            harness.sync.pull(True)
        assert decoy.read_bytes() == b"decoy"
        if change != "missing":
            assert target.read_bytes() == (
                b"replaced" if change == "content" else b"original"
            )
        harness.db.delete_pull_meme.assert_not_called()
        commit._apply_metadata.assert_not_called()
        assert not commit.journal_path.exists()
        return

    preview = harness.sync.preview("pull", True)
    assert preview["delete_count"] == 1

    if change == "file":
        replace_local()
    elif change == "id":
        row["id"] = 2
    elif change == "path":
        new_directory = assets.cache_dir / "moved"
        new_directory.mkdir()
        target = target.rename(new_directory / target.name)

    result = harness.sync.pull(True, approval=preview["approval"])

    if change == "none":
        assert result["removed_local"] == 1
        assert not target.exists()
        harness.db.delete_pull_meme.assert_called_once_with(
            1, "local.png", hashlib.sha256(b"original").hexdigest(), "album"
        )
    else:
        harness.db.delete_pull_meme.assert_not_called()
        assert target.read_bytes() == (
            b"replaced" if change in {"file", "after_commit"} else b"original"
        )
        if change == "after_commit":
            assert (
                result["committed"]
                and result["partial"]
                and result["removal_interrupted"]
            )
            assert result["removed_local"] == 0
            assert "重新预览" in result["failed_files"][0]["error"]
        else:
            assert result["outcome"] == "failed"
            assert "重新预览" in result["error"]
            commit._apply_metadata.assert_not_called()
    assert not commit.journal_path.exists()
    assert decoy.read_bytes() == b"decoy"


def test_confirmed_push_validates_then_deletes_only_approved_set(harness):
    local_files(harness, {"new.png": b"new"})
    harness.host.remote.update(
        {"/memes/old.png": b"old", "/memes/orphan.png": b"orphan"}
    )
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(
        manifest({"old.png": b"old"})
    ).encode()
    preview = harness.sync.preview("push", True)
    result = harness.sync.push(True, approval=preview["approval"])
    assert result["uploaded"] == result["deleted"] == 1
    assert result["final_manifest_committed"] is True
    assert "/memes/old.png" not in harness.host.remote
    assert "/memes/orphan.png" in harness.host.remote


def test_confirmed_first_push_uses_empty_listing_to_initialize_store(harness):
    local_files(harness, {"new.png": b"new"})
    preview = harness.sync.preview("push", False)
    assert preview["replace_count"] == 0
    assert not harness.host.remote
    result = harness.sync.push(False, approval=preview["approval"])
    assert result["uploaded"] == 1
    assert result["final_manifest_committed"] is True
    assert harness.host.remote["/memes/new.png"] == b"new"


@pytest.mark.parametrize(
    ("stop", "confirmed", "final"),
    [
        ("cancel", "upload", True),
        ("cancel", "replace", True),
        ("cancel", "delete", True),
        ("cancel", "skip", False),
        ("shutdown", "upload", False),
        ("host_closed", "upload", False),
        ("deadline", "upload", False),
        ("upload_failed", "upload", False),
    ],
)
def test_push_cancel_with_real_service_session(
    harness, monkeypatch, stop, confirmed, final
):
    host = harness.host
    local = {"fresh.png": b"new"}
    remote = dict(local) if confirmed != "upload" else {}
    if confirmed == "upload":
        local["pending.png"] = b"pending"
    if confirmed == "replace":
        local = {"a.png": b"same-a", "b.png": b"updated-b", "c.png": b"same-c"}
        remote = {**local, "b.png": b"old-b"}
    harness.values["sync_threads"] = 1
    if confirmed == "delete":
        local = {"new.png": b"new-file", **local}
        remote = {"old-a.png": b"old", "old-b.png": b"old", **remote}
    local_files(harness, local)
    index_key = "/" + plan.REMOTE_INDEX
    host.remote.update({f"/memes/{name}": data for name, data in remote.items()})
    host.remote[index_key] = original = json.dumps(manifest(remote)).encode()
    approval = harness.sync.preview("push", confirmed == "delete")["approval"]

    host._lock = threading.RLock()
    host._changed = threading.Condition(host._lock)
    host._closed = False
    host._generations = {}
    host._service_owners = {}
    host.executor = None
    host.status = Mock(return_value={"can_use": True})
    host._plugin_busy = Mock(return_value=False)
    host.permissions = Mock()
    settings = host.settings
    host.settings = Mock()
    host.settings.read.return_value = settings
    host.descriptor = Mock(
        return_value=(
            {"active": "v1"},
            host.directory,
            {
                "services": [
                    {
                        "id": "arbitrary.store",
                        "protocol": "object-store",
                        "version": 1,
                        "uses": [],
                        "open_schema": {"type": "object", "additionalProperties": True},
                    }
                ],
                "settings": {"schema": {"type": "object"}},
            },
        )
    )
    host.reserve_service_scope = ExtensionHost.reserve_service_scope.__get__(host)

    workspace = host.directory / "service-workspace"
    workspace.mkdir()
    host.workspace_factory = Mock()
    host.workspace_factory.create.return_value = SimpleNamespace(
        path=workspace, cleanup=lambda: shutil.rmtree(workspace)
    )
    host.drain_service_callbacks = Mock()
    host.release_service_scope = lambda _owner, scope: host._service_owners.pop(
        scope.task_id
    )
    host.service_owner = ExtensionHost.service_owner.__get__(host)
    rpc_calls = []

    def start_worker(scope, register):
        lease = Mock()
        lease.poll.return_value = None

        def release():
            lease.poll.return_value = 0

        lease.release.side_effect = lease.terminate.side_effect = (
            lease.kill.side_effect
        ) = release
        register(lease)
        sessions = {}

        def rpc(method, params, timeout):
            if method == "service.open":
                handle = str(len(sessions))
                sessions[handle] = FakeSession(host._service_owners[scope.task_id])
                return {"handle": handle}
            session = sessions[params["handle"]]
            if method == "service.close":
                return session.close()
            assert method == "service.call"
            name, args = params["method"], params["arguments"]
            rpc_calls.append((name, args.get("key"), timeout))
            if name == "upload_file" and args["key"] == index_key:
                harness.mutations.validate_lease(service._runtime().lease)
                if stop == "upload_failed":
                    return False
            result = session.call(name, args, timeout)
            if (name, args.get("key")) == {
                "upload": ("upload_file", "/memes/fresh.png"),
                "replace": ("upload_file", "/memes/b.png"),
                "delete": ("delete_file", "/memes/old-a.png"),
                "skip": ("file_exists", "/memes/fresh.png"),
            }[confirmed]:
                if stop == "shutdown":
                    host.coordinator.shutdown(timeout=0, child_grace=0)
                else:
                    host.coordinator.cancel(scope.operation._record.kind)
                if stop == "host_closed":
                    ExtensionHost.shutdown(host)
            return result

        return _AuthorizedServiceHandle(host, scope, SimpleNamespace(call=rpc))

    host.start_service_worker = start_worker
    real_finish = ServiceSession.finish_upload

    def finish_upload(session, arguments, deadline):
        assert session.owner.operation.cancel_requested
        with pytest.raises(RuntimeError, match="service_closed"):
            session.call("file_exists", {"key": index_key})
        with pytest.raises(RuntimeError, match="service_owner_closed"):
            session.owner.open({})
        return real_finish(session, arguments, deadline)

    monkeypatch.setattr(ServiceSession, "finish_upload", finish_upload)
    if stop == "deadline":
        monkeypatch.setattr("ohmymeme.application.sync.push.FINAL_INDEX_TIMEOUT", 0)

    result = harness.sync.push(confirmed == "delete", approval=approval)
    assert result["final_manifest_committed"] is final, result
    assert result["cancelled"]
    if confirmed == "skip":
        assert not result["committed"]
    else:
        assert result["committed"] and result["partial"]
        if not final:
            assert any("收尾" in failure["error"] for failure in result["failed_files"])

    index_writes = [
        timeout
        for name, key, timeout in rpc_calls
        if name == "upload_file" and key == index_key
    ]
    if final or stop == "upload_failed":
        assert len(index_writes) == 1 and 0 < index_writes[0] <= 60
    else:
        assert not index_writes
    if final:
        entries = json.loads(host.remote[index_key])["memes"]
        assert [entry["filename"] for entry in entries] == {
            "delete": ["old-b.png", "fresh.png", "new.png"],
            "replace": ["a.png", "b.png", "c.png"],
            "upload": ["fresh.png"],
        }[confirmed]
        assert [entry["sort_order"] for entry in entries] == list(range(len(entries)))
        if confirmed == "replace":
            assert (result["skipped"], result["uploaded"]) == (1, 1)
            assert entries[1]["sha256"] == hashlib.sha256(local["b.png"]).hexdigest()
    else:
        assert host.remote[index_key] == original
    assert not host._service_owners and not workspace.exists()


def test_scoped_push_stops_if_unindexed_overwrite_cannot_be_enumerated(harness):
    local_files(harness, {"a.png": b"new"})
    harness.host.remote["/memes/a.png"] = b"unindexed"
    approved = harness.sync.preview("push", False)
    assert approved["replace_count"] == 1

    def fail_listing(_session, method, args):
        if method == "list_files" and args["prefix"] == "/memes":
            raise SyncError("no listing access")
        if method == "file_exists":
            return False
        return NotImplemented

    harness.host.on_call = fail_listing
    with pytest.raises(SyncError, match="无法确认远端同名文件"):
        harness.sync.preview("push", False)
    result = harness.sync.push(False, approval=approved["approval"])
    assert result["outcome"] == "failed"
    assert harness.host.remote == {"/memes/a.png": b"unindexed"}
    assert not any(method in {"upload_file", "ensure_remote_dir"} for _, method, _, _ in harness.host.calls)


@pytest.mark.parametrize("heartbeat_ack", [True, False])
def test_scoped_push_reports_only_acknowledged_heartbeat_after_upload_failure(harness, heartbeat_ack):
    local_files(harness, {"new.png": b"new"})
    preview = harness.sync.preview("push", False)

    def upload(_session, method, args):
        if method == "upload_file":
            return heartbeat_ack if args["key"].endswith(plan.REMOTE_INDEX) else False
        return NotImplemented

    harness.host.on_call = upload
    result = harness.sync.push(False, approval=preview["approval"])
    assert result["heartbeat_manifest_committed"] is heartbeat_ack
    assert result["committed"] is heartbeat_ack
    assert result["partial"] is heartbeat_ack
    assert result["final_manifest_committed"] is False
    assert result["uploaded"] == 0


@pytest.mark.parametrize("index_readable", [True, False])
def test_scoped_orphans_never_treat_failed_existence_probe_as_empty_index(harness, index_readable):
    harness.host.remote["/memes/keep.png"] = b"indexed"
    harness.host.remote["/memes/stray.png"] = b"stray"
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(manifest({"keep.png": b"indexed"})).encode()

    def collapse_existence(_session, method, args):
        if method == "file_exists":
            return False
        if method == "download_file" and args["key"].endswith(plan.REMOTE_INDEX) and not index_readable:
            return False
        return NotImplemented

    harness.host.on_call = collapse_existence
    scan = harness.sync.cleanup_remote_orphans()
    if index_readable:
        assert scan["orphans"] == ["stray.png"]
        assert harness.sync.cleanup_remote_orphans(True, scan["approval"])["removed"] == 1
    else:
        assert not scan["ok"]
        assert "远端索引" in scan["error"]
        assert not harness.sync.cleanup_remote_orphans(True, "invalid")["ok"]
        assert not any(method == "delete_file" for _, method, _, _ in harness.host.calls)
    assert harness.host.remote["/memes/keep.png"] == b"indexed"


@pytest.mark.parametrize("change", ["added", "removed", "selection", "settings"])
def test_confirmed_orphan_cleanup_rejects_changed_scan_or_target(harness, change):
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(manifest({})).encode()
    harness.host.remote["/memes/old.png"] = b"old"
    scan = harness.sync.cleanup_remote_orphans()
    assert scan["orphans"] == ["old.png"]
    if change == "added":
        harness.host.remote["/memes/new.png"] = b"new"
    elif change == "removed":
        harness.host.remote.pop("/memes/old.png")
    elif change == "selection":
        harness.values["sync_connection"]["plugin_id"] = "another.vendor"
    else:
        harness.host.settings["prefix"] = "two"
    result = harness.sync.cleanup_remote_orphans(True, scan["approval"])
    assert not result["ok"]
    assert "重新扫描" in result["error"]
    assert not any(method == "delete_file" for _, method, _, _ in harness.host.calls)


def test_confirmed_orphan_cleanup_reports_files_deleted_before_failure(harness):
    harness.host.remote.update({"/memes/a.png": b"one", "/memes/b.png": b"two"})
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(manifest({})).encode()
    scan = harness.sync.cleanup_remote_orphans()
    harness.host.on_call = lambda session, method, args: (
        False if method == "delete_file" and args["key"] == "/memes/b.png" else NotImplemented
    )
    result = harness.sync.cleanup_remote_orphans(True, scan["approval"])
    assert (result["ok"], result["removed"], result["failed"]) == (False, 1, 1)
    assert "/memes/a.png" not in harness.host.remote
    assert "/memes/b.png" in harness.host.remote
    assert all(runtime.lease is not None for _, method, _, runtime in harness.host.calls if method == "delete_file")


# 真正 push 算法并发调用两个独立连接，共享一次 operation/owner。
def test_push_unknown_service_concurrency_and_context(harness):
    files = {"one.png": b"first", "two.png": b"second"}
    local_files(harness, files)
    harness.host.barrier = threading.Barrier(2)
    result = harness.sync.push()
    assert result["uploaded"] == 2
    assert result["errors"] == 0
    assert len(harness.host.owners) == 1
    owner = harness.host.owners[0]
    assert len(owner.sessions) == 3
    for session in owner.sessions:
        assert [call[0] for call in session.calls[:2]] == [
            "connect",
            "clear_directory_cache",
        ]
    for _session, _method, arguments, runtime in harness.host.calls:
        if runtime is not None:
            assert runtime.operation is owner.operation
            assert runtime.lease is not None
        if "path" in arguments:
            assert not Path(arguments["path"]).is_absolute()
            assert str(harness.cfg.cache_dir) not in json.dumps(arguments)
    names = [path for path, _data in harness.host.staged]
    assert len(set(names)) == len(names)
    assert harness.host.remote["/memes/one.png"] == files["one.png"]
    published = json.loads(harness.host.remote["/" + plan.REMOTE_INDEX])
    assert {entry["filename"] for entry in published["memes"]} == set(files)
    assert harness.mutations.generation == 1
    assert harness.sync.get_sync_progress()["status"] == "done"
    assert_drained(harness)


# 相同哈希必须复核远端存在；存在则保留跳过与清单语义。
def test_push_unchanged_file_skips_only_confirmed_remote(harness):
    local_files(harness, {"one.png": b"same"})
    harness.host.remote["/memes/one.png"] = b"same"
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(
        manifest({"one.png": b"same"})
    ).encode()
    result = harness.sync.push()
    assert result["skipped"] == 1
    assert result["uploaded"] == 0
    assert not any(
        method == "upload_file" and arguments["key"].startswith("/memes/")
        for _session, method, arguments, _runtime in harness.host.calls
    )
    assert_drained(harness)


# 远端畸形结果中止 push，心跳不声明失败项，资源都真实收口。
def test_push_failure_only_publishes_confirmed_snapshot_without_committing(
    harness, monkeypatch
):
    local_files(harness, {"one.png": b"one"})
    hook = Mock()
    monkeypatch.setattr(threading, "excepthook", hook)

    # 回应不能被解释为上传成功。
    def on_call(_session, method, arguments):
        if method == "upload_file" and arguments["key"].startswith("/memes/"):
            return "not a boolean"
        return NotImplemented

    harness.host.on_call = on_call
    with pytest.raises(SyncError, match="上传失败"):
        harness.sync.push()
    heartbeat = json.loads(harness.host.remote["/" + plan.REMOTE_INDEX])
    assert heartbeat["memes"] == []
    assert harness.mutations.generation == 0
    assert harness.sync.get_sync_progress()["status"] == "error"
    key = harness.host.owners[0].operation._record.kind
    assert harness.host.coordinator.query(key).state is TaskState.FAILED
    assert hook.call_count == 0
    assert_drained(harness)


# 写操作仍服从既有 mutation 忙碌错误，不创建游离的 owner。
def test_existing_mutation_blocks_write(harness, monkeypatch):
    monkeypatch.setattr(threading, "excepthook", Mock())
    with harness.mutations.mutation("local.writer"):
        with pytest.raises(RemoteMutationBusyError):
            harness.sync.upload_index()
    assert not harness.host.owners
    assert harness.mutations.generation == 0


# 未配置或未绑定不能使用旧字段、全局配置或当前宿主解释器作为后端。
def test_selection_and_binding_fail_closed(harness):
    harness.values.pop("sync_connection")
    assert "未配置" in harness.sync.sync_test()
    assert not harness.host.owners
    harness.values["sync_connection"] = {
        "plugin_id": "unknown.vendor",
        "service_id": "arbitrary.store",
        "arguments": {"opaque": "value"},
    }
    harness.sync.bind_extensions(None)
    assert "未绑定" in harness.sync.sync_test()
    with pytest.raises(SyncError, match="未绑定"):
        get_backend(harness.cfg)


@pytest.mark.parametrize(
    "value",
    [
        {"plugin_id": "anything"},
        "unknown",
        {"plugin_id": "", "service_id": "x", "arguments": {}},
    ],
)
# 连接是固定结构的不透明引用，无法按旧 sync_type 推导 provider。
def test_connection_reference_shape(value):
    with pytest.raises(SyncError, match="配置无效"):
        connection({"sync_connection": value})


@pytest.mark.parametrize(
    "method", ["download_index", "sync_test", "cleanup_remote_orphans"]
)
# 远端只读有真实资源记录，但不申请图库写 mutation。
def test_remote_readers_do_not_take_library_write_lease(harness, method):
    if method == "cleanup_remote_orphans":
        harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(manifest({})).encode()
    with harness.mutations.mutation("local.other-write"):
        result = getattr(harness.sync, method)()
    if method == "cleanup_remote_orphans":
        assert result["ok"] and not result["orphans"] and result["approval"]
    else:
        assert result in (None, "ok")
    assert len(harness.host.owners) == 1
    assert harness.mutations.generation == 0
    assert len(harness.mutations.get_transcript()) == 2
    assert_drained(harness)


# 活动网络探测不阻止不相干本地只读任务，且进程/staging 已登记。
def test_reader_inventory_and_unrelated_local_task(harness):
    entered, release = threading.Event(), threading.Event()

    # 只阻塞假 RPC，便于主线程观察真实 coordinator 清单。
    def on_call(_session, method, _arguments):
        if method == "test_connection":
            entered.set()
            assert release.wait(3)
        return NotImplemented

    harness.host.on_call = on_call
    result = []
    thread = threading.Thread(target=lambda: result.append(harness.sync.sync_test()))
    thread.start()
    try:
        assert entered.wait(3)
        operation = harness.host.owners[0].operation
        snapshot = harness.host.coordinator.query(operation._record.kind)
        assert snapshot.inventory.processes
        assert snapshot.inventory.temporary
        assert snapshot.inventory.database_leases == 1
        assert snapshot.inventory.config_leases == 1
        assert "operation_busy" in harness.sync.sync_test()
        assert len(harness.host.owners) == 1
        local = threading.Event()
        harness.host.coordinator.start(TaskKind.CACHE_RESCAN, lambda _ctx: local.set())
        assert local.wait(2)
    finally:
        release.set()
        thread.join(3)
    assert result == ["ok"]
    assert_drained(harness)


# 所有索引和删除入口都消费相同 object-store 会话及写 lease。
def test_index_and_cleanup_mutations(harness):
    local_files(harness, {"one.png": b"one"})
    assert harness.sync.upload_index() is True
    assert harness.sync.download_index()["memes"][0]["filename"] == "one.png"
    harness.host.remote["/memes/one.png"] = b"one"
    harness.host.remote["/memes/orphan.png"] = b"orphan"
    assert not harness.sync.cleanup_remote_orphans(True)["ok"]
    scan = harness.sync.cleanup_remote_orphans()
    result = harness.sync.cleanup_remote_orphans(True, scan["approval"])
    assert (result["ok"], result["orphans"], result["removed"]) == (True, ["orphan.png"], 1)
    assert harness.sync.delete_all_remote() == {"ok": True, "deleted": 1}
    assert harness.mutations.generation == 3
    assert len(harness.host.owners) == 5
    assert_drained(harness)


# pull 仍经既有提交服务，文件 staging 不把 journal/缓存目标传给插件。
def test_pull_keeps_commit_callbacks_and_operation_cancel_hook(harness, monkeypatch):
    remote = manifest({"remote.png": b"remote-image"})
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(remote).encode()
    harness.host.remote["/memes/remote.png"] = b"remote-image"
    received = []

    # 假 commit 仅验证接线，不执行 DB、真实图片解码或 journal 集成。
    class Commit:
        def commit(self, projection, download, cancelled=None, *, staged=None):
            # 此时真实 operation 未取消，下载仍须走窄 staging 适配器。
            assert cancelled is not None and not cancelled()
            destination = harness.cfg.cache_dir / "host-journal-staging"
            assert download(projection.memes[0], destination)
            staged(destination.stat().st_size)
            received.append(destination.read_bytes())
            harness.db.apply_remote_pull_metadata(projection.to_data())
            harness.write(projection.to_data())
            return {"skipped": [], "cleanup_pending": False}

    harness.sync._pull_commit = Commit()
    result = harness.sync.pull()
    assert result["downloaded"] == 1
    assert received == [b"remote-image"]
    harness.db.apply_remote_pull_metadata.assert_called_once()
    assert len(harness.host.owners) == 1
    assert harness.mutations.generation == 1
    assert_drained(harness)


# 协调器取消进入既有 pull commit 回调，保持 cancelled 结果且不 commit lease。
def test_pull_coordinator_cancellation_preserves_result(harness, monkeypatch):
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(manifest({})).encode()
    commit = Mock()

    # 在提交边界发起取消，不启动任何外部 worker。
    def cancelled(_projection, _download, cancelled=None, *, staged=None):
        owner = harness.host.owners[0]
        harness.host.coordinator.cancel(owner.operation._record.kind)
        assert cancelled()
        raise PullCommitError("cancelled")

    commit.commit.side_effect = cancelled
    harness.sync._pull_commit = commit
    result = harness.sync.pull()
    assert result["cancelled"] is True
    assert harness.sync.get_sync_progress()["status"] == "cancelled"
    assert harness.mutations.generation == 0
    key = harness.host.owners[0].operation._record.kind
    assert harness.host.coordinator.query(key).state is TaskState.CANCELLED
    assert_drained(harness)


# 下载期间取消要清当前尚未进 journal 的 stage，再回到既有取消结果。
def test_pull_cancel_during_download_cleans_unjournaled_stage(harness, monkeypatch):
    remote = manifest({"remote.png": b"remote"})
    harness.host.remote["/" + plan.REMOTE_INDEX] = json.dumps(remote).encode()
    stage = harness.cfg.cache_dir / ".pull-stage-current.tmp"
    commit = Mock()

    # 只在假插件的图片下载点取消，清单读取保持正常。
    def on_call(session, method, arguments):
        if method == "download_file" and arguments["key"].startswith("/memes/"):
            harness.host.coordinator.cancel(session.owner.operation._record.kind)
            raise RuntimeError("private plugin parameters")
        return NotImplemented

    # 这个 stage 尚未登记在提交服务的 entries/journal 中。
    def perform(projection, download, cancelled=None, *, staged=None):
        stage.write_bytes(b"")
        with pytest.raises(PullCommitError, match="cancelled") as error:
            download(projection.memes[0], stage)
        assert not stage.exists()
        assert cancelled()
        raise error.value

    harness.host.on_call = on_call
    commit.commit.side_effect = perform
    harness.sync._pull_commit = commit
    assert harness.sync.pull()["cancelled"] is True
    assert harness.mutations.generation == 0
    assert_drained(harness)


# 原始异常参数不能进入公共结果、进度或日志。
def test_plugin_errors_never_escape_to_results_or_logs(harness, caplog):
    secret = "token=should-not-appear"

    # 伪造携带 secret 的任意插件错误。
    def on_call(_session, method, _arguments):
        if method == "test_connection":
            raise RuntimeError(secret)
        return NotImplemented

    harness.host.on_call = on_call
    result = harness.sync.sync_test()
    assert result != "ok"
    assert secret not in result + caplog.text + str(harness.sync.get_sync_progress())
    assert_drained(harness)


@pytest.fixture
# 适配器单测只需要一个普通 owner workspace 与 mock 会话。
def adapter_owner(tmp_path):
    workspace = tmp_path / "owner"
    workspace.mkdir()
    session = Mock()
    session.call.return_value = True
    owner = SimpleNamespace(
        scope=SimpleNamespace(workspace=workspace), open=Mock(return_value=session)
    )
    return owner, session


# 上传和下载都只传相对 staging，重复调用/多会话路径不冲突。
def test_adapter_unique_staging_and_file_projection(adapter_owner, tmp_path):
    owner, session = adapter_owner
    paths = []

    # 模拟插件只能在 owner workspace 内接收相对文件名。
    def call(method, arguments, timeout):
        if method in ("upload_file", "download_file"):
            relative = arguments["path"]
            paths.append(relative)
            assert not Path(relative).is_absolute()
            path = owner.scope.workspace / relative
            if method == "upload_file":
                assert path.read_bytes() == b"source"
            else:
                path.write_bytes(b"downloaded")
        return True

    session.call.side_effect = call
    source = tmp_path / "private-cache.png"
    source.write_bytes(b"source")
    first, second = ObjectStoreBackend(owner), ObjectStoreBackend(owner)
    assert first.upload_file(source, "/memes/a.png") is True
    assert first.upload_file(source, "/memes/a.png") is True
    assert second.download_file("/memes/b.png", tmp_path / "target") is True
    assert (tmp_path / "target").read_bytes() == b"downloaded"
    assert len(set(paths)) == 3
    assert not list(owner.scope.workspace.rglob("*.png"))
    first.close()
    first.close()
    second.close()
    assert not list(owner.scope.workspace.iterdir())


@pytest.mark.parametrize("value", [1, "yes", {}, None])
@pytest.mark.parametrize(
    "method", ["upload_file", "download_file", "file_exists", "delete_file"]
)
# 所有需要布尔结果的端口拒绝 truthy 或空值，不假装远端已提交。
def test_adapter_boolean_results_are_strict(adapter_owner, tmp_path, method, value):
    owner, session = adapter_owner
    session.call.return_value = value
    backend = ObjectStoreBackend(owner)
    local = tmp_path / "source"
    local.write_bytes(b"source")
    arguments = {
        "upload_file": (local, "/key"),
        "download_file": ("/key", local),
        "file_exists": ("/key",),
        "delete_file": ("/key",),
    }
    try:
        with pytest.raises(SyncError, match="返回类型无效"):
            getattr(backend, method)(*arguments[method])
    finally:
        backend.close()


# 危险 basename 和未知类型直接过滤，顶层未知结果拒绝。
def test_adapter_filters_untrusted_listing(adapter_owner):
    owner, session = adapter_owner
    backend = ObjectStoreBackend(owner)
    session.call.return_value = [
        "good.png",
        "../bad",
        "/absolute",
        ".hidden",
        "C:bad",
        "nul\x00name",
        None,
        {},
        3,
    ]
    assert backend.list_files("/memes") == ["good.png"]
    session.call.return_value = {"files": ["good.png"]}
    with pytest.raises(SyncError, match="list_files"):
        backend.list_files("/memes")
    backend.close()


# RPC 超时或关闭失败时不提前删 staging，也不靠 TemporaryDirectory finalizer 回收。
def test_adapter_retains_staging_until_session_drained(adapter_owner, tmp_path):
    owner, session = adapter_owner
    source = tmp_path / "source"
    source.write_bytes(b"source")
    backend = ObjectStoreBackend(owner)
    session.call.side_effect = TimeoutError("sensitive argument")
    with pytest.raises(SyncError, match="调用失败"):
        backend.upload_file(source, "/key")
    staged = list(owner.scope.workspace.rglob("*"))
    assert any(path.is_file() for path in staged)
    session.close.side_effect = TimeoutError("sensitive argument")
    with pytest.raises(SyncError, match="关闭失败"):
        backend.close()
    assert all(path.exists() for path in staged)
    session.close.side_effect = None
    backend.close()
    assert not list(owner.scope.workspace.iterdir())


# 算法 namespace 不消费配置中的任何底层字段。
def test_namespace_is_protocol_agnostic():
    cfg = Mock()
    cfg.get.side_effect = AssertionError("must not inspect config")
    assert plan._remote_root(cfg) == ""


# 模块兼容入口可注入明确假工厂，但不会自动发现具体 provider。
def test_backend_explicit_factory_only():
    fake = Mock()
    runtime = SimpleNamespace(backend_factory=lambda: fake)
    assert get_backend({}, runtime=runtime) is fake
    with pytest.raises(SyncError, match="未绑定"):
        get_backend({"sync_type": "arbitrary"})
