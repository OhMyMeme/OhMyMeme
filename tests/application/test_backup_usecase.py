from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ohmymeme.application.backup import BackupService
from ohmymeme.domain import TaskKind
from ohmymeme.ports.backup import InvalidBackupPackage


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (InvalidBackupPackage("broken"), "error", "invalid_package"),
        (OSError("disk"), "error", "io_error"),
        (InterruptedError("cancel"), "cancelled", "cancelled"),
        (ValueError("other"), "error", "operation_failed"),
    ],
)
def test_backup_worker_maps_errors_and_drains_resources(error, status, code):
    context = SimpleNamespace(
        lease=Mock(side_effect=lambda _: nullcontext()),
        cancel_requested=False,
        update_progress=Mock(),
        fail=Mock(),
    )
    lease = Mock()
    mutations = SimpleNamespace(mutation=Mock(return_value=nullcontext(lease)))
    database = Mock()
    database.has_any_data.return_value = False
    config = SimpleNamespace(
        data_dir="data", cache_dir="cache", get=lambda key, default=None: default
    )
    archive = Mock()
    archive.restore.side_effect = error
    operations = Mock()
    operations.query.return_value = None
    def start(kind, run):
        run(context)
        return SimpleNamespace(task_id="1")

    operations.start.side_effect = start
    rebuild = Mock()
    service = BackupService(config, database, rebuild, mutations, operations, archive)

    assert service.start("backup.zip") == {"ok": True, "started": True}
    state = service.get_progress()
    assert (state["status"], state["error_code"]) == (status, code)
    database.close.assert_called_once_with()
    rebuild.assert_not_called()
    lease.commit.assert_not_called()
    if status == "error":
        context.fail.assert_called_once_with(code)
    else:
        context.fail.assert_not_called()


@pytest.mark.parametrize("restore", [False, True])
def test_worker_runs_archive_inside_write_gate_and_commits_restore_only(restore):
    events = []
    lease = Mock()
    lease.commit.side_effect = lambda: events.append("commit")

    class Gate:
        def mutation(self, name):
            expected = TaskKind.BACKUP_RESTORE if restore else TaskKind.BACKUP_CREATE
            assert name == expected.value
            events.append("gate")
            return nullcontext(lease)

    context = SimpleNamespace(
        lease=lambda _: nullcontext(), cancel_requested=False,
        update_progress=Mock(), fail=Mock(),
    )
    database = Mock()
    database.has_any_data.return_value = False
    config = SimpleNamespace(
        data_dir="data", cache_dir="cache", get=lambda key, default=None: default
    )
    archive = Mock()
    archive.directory.return_value = "backups"
    archive.create.side_effect = lambda *args: events.append("create") or {"ok": True}
    archive.restore.side_effect = lambda *args: events.append("restore") or {"ok": True}
    operations = Mock()
    operations.query.return_value = None

    def start(kind, run):
        run(context)
        return SimpleNamespace(task_id="1")

    operations.start.side_effect = start
    service = BackupService(
        config, database, lambda: events.append("manifest"), Gate(), operations, archive
    )
    assert service.start("backup.zip" if restore else None)["ok"]
    assert events == (
        ["gate", "restore", "manifest", "commit"]
        if restore else ["gate", "manifest", "create"]
    )
    database.close.assert_called_once_with()
