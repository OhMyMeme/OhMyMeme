from contextlib import nullcontext
from types import SimpleNamespace

from ohmymeme.adapters.sqlite.events import EventStore
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.library.transactions import LibraryWriteGate
from ohmymeme.application.operations.coordinator import OperationCoordinator
from ohmymeme.application.sync.service import SyncService


def test_interrupted_sync_reuses_reserved_event_without_remote_retry(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    store = EventStore(db, lambda topic: ["consumer"], eligible=lambda *_: True)
    try:
        store.begin_sync("operation-1", "push")
        assert store.claim("consumer") is None
        assert store.recover_interrupted_sync() == 1
        event = store.claim("consumer")
        assert event["payload"]["status"] == "interrupted"
        assert event["payload"]["remote_outcome"] == "unknown"
        assert store.recover_interrupted_sync() == 0
    finally:
        db.close()


def test_sync_finished_is_persisted_after_real_operation_drains(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    gate = LibraryWriteGate(tmp_path)
    coordinator = OperationCoordinator()
    host = SimpleNamespace(
        coordinator=coordinator,
        service_owner=lambda *args: nullcontext(object()),
    )
    config = SimpleNamespace(
        get=lambda key: {
            "sync_connection": {
                "plugin_id": "fixture",
                "service_id": "store",
                "arguments": {},
            }
        }.get(key)
    )
    sync = SyncService(
        config, db, lambda: None, lambda _: None, gate, object(), lambda *_: None
    )
    sync.bind_extensions(host)
    store = EventStore(db, lambda topic: ["consumer"], eligible=lambda *_: True)
    sync.bind_events(store)
    try:
        result = sync._sync_operation("push", lambda: {"ok": True}, mutate=True)
        assert result == {"ok": True}
        event = store.claim("consumer")
        assert event["topic"] == "sync.finished"
        assert event["payload"]["status"] == "completed"
        assert event["payload"]["kind"] == "push"
    finally:
        coordinator.shutdown(timeout=2, child_grace=0)
        gate.close()
        db.close()
