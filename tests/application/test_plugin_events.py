import io

import pytest
from PIL import Image

from ohmymeme.adapters.filesystem.assets import AssetPaths
from ohmymeme.adapters.filesystem.import_files import ImportFiles
from ohmymeme.adapters.media.import_decoder import ImportDecoder
from ohmymeme.adapters.sqlite.events import EventStore
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.library.transactions import LibraryWriteGate
from ohmymeme.application.plugin.events import EventDispatcher
from ohmymeme.application.imports.service import ImageImportService
from ohmymeme.domain.imports import ImportBytes
from ohmymeme.adapters.sqlite.imports import ImportMetadata
from ohmymeme.domain.errors import EventQueueFull


def png(color):
    result = io.BytesIO()
    Image.new("RGB", (2, 2), color).save(result, "PNG")
    return result.getvalue()


@pytest.fixture
def setup(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    gate = LibraryWriteGate(tmp_path)
    now = [100.0]
    events = EventStore(
        db,
        lambda topic: ["fixture"] if topic == "import.completed" else [],
        eligible=lambda plugin, topic: plugin == "fixture",
        clock=lambda: now[0],
        queue_limit=1,
    )
    service = ImageImportService(
        ImportMetadata(db, events),
        ImportFiles(AssetPaths(tmp_path, tmp_path / "cache")),
        lambda: None,
        ImportDecoder(),
        mutation_coordinator=gate,
    )
    yield db, gate, events, service, now
    gate.close()
    db.close()


def test_import_deliver_ack_and_retry(setup):
    db, _, events, service, now = setup
    result = service.import_bytes(ImportBytes(png("red"), "red.png"))
    sent = []

    def send(channel, event):
        with db.write_unit() as conn:
            assert conn.execute("SELECT 1").fetchone()[0] == 1
        sent.append((channel, event))

    dispatcher = EventDispatcher(events, send)
    assert dispatcher.deliver_one("fixture")
    event = sent[0][1]
    assert event["payload"]["imported_ids"] == list(result.imported_ids)
    assert not events.ack("other", event["event_id"], event["token"])
    now[0] += 61
    assert dispatcher.deliver_one("fixture")
    retried = sent[1][1]
    assert retried["event_id"] == event["event_id"]
    assert not events.ack("fixture", event["event_id"], event["token"])
    assert events.ack("fixture", retried["event_id"], retried["token"])
    assert events.ack("fixture", retried["event_id"], retried["token"])
    assert events.prune_acked() == 1
    assert db.get_by_hash("") is None


def test_full_queue_rolls_back_import(setup):
    db, _, events, service, _ = setup
    service.import_bytes(ImportBytes(png("red"), "red.png"))
    with pytest.raises(EventQueueFull):
        service.import_bytes(ImportBytes(png("blue"), "blue.png"))
    assert len(db.search()) == 1
    with db.write_unit() as conn:
        assert not conn.execute("SELECT count(*) FROM operation_receipts").fetchone()[0]
        assert conn.execute("SELECT count(*) FROM event_outbox").fetchone()[0] == 1


def test_no_subscribers_no_events(setup):
    db, _, _, service, _ = setup
    service._metadata._events.subscribers = lambda topic: []
    service.import_bytes(ImportBytes(png("red"), "red.png"))
    with db.write_unit() as conn:
        assert conn.execute("SELECT count(*) FROM event_outbox").fetchone()[0] == 0
        assert not conn.execute("SELECT count(*) FROM operation_receipts").fetchone()[0]


def test_revoked_subscription_is_not_acked_or_delivered(setup):
    db, _, events, service, _ = setup
    service.import_bytes(ImportBytes(png("red"), "red.png"))
    events.eligible = lambda *_: False
    assert events.claim("fixture") is None
    with db.write_unit() as conn:
        row = conn.execute("SELECT state FROM event_deliveries").fetchone()
        assert row["state"] == "pending"


def test_recovery_finalizes_committed_metadata_before_journal_advance(setup):
    db, _, events, service, _ = setup
    original = service._write_import_journal

    class Crash(BaseException):
        pass

    def crash(record):
        if record["phase"] == "db_committed":
            raise Crash()
        original(record)

    service._write_import_journal = crash
    with pytest.raises(Crash):
        service.import_bytes(ImportBytes(png("red"), "red.png"))
    assert events.claim("fixture") is None
    service._write_import_journal = original
    assert service.recover()
    assert len(db.search()) == 1
    assert events.claim("fixture")["topic"] == "import.completed"


def test_recovery_rolls_back_metadata_phase_without_receipt(setup, tmp_path):
    db, _, events, service, _ = setup
    original = service._write_import_journal

    class Crash(BaseException):
        pass

    def crash(record):
        original(record)
        if record["phase"] == "metadata_committing":
            raise Crash()

    service._write_import_journal = crash
    with pytest.raises(Crash):
        service.import_bytes(ImportBytes(png("red"), "red.png"))
    service._write_import_journal = original
    assert service.recover()
    assert db.search() == []
    assert not list((tmp_path / "cache").glob("*.png"))
    assert events.claim("fixture") is None
    with db.write_unit() as conn:
        assert (
            conn.execute("SELECT count(*) FROM operation_receipts").fetchone()[0] == 0
        )
        assert conn.execute("SELECT count(*) FROM event_outbox").fetchone()[0] == 0


def test_recovery_after_marker_removal_failure_does_not_undo_ready_event(setup):
    db, _, events, service, _ = setup
    clear = service._clear_import_journal
    service._clear_import_journal = lambda: (_ for _ in ()).throw(OSError("marker"))
    with pytest.raises(OSError, match="marker"):
        service.import_bytes(ImportBytes(png("red"), "red.png"))
    service._clear_import_journal = clear
    assert service.recover()
    assert len(db.search()) == 1
    with db.write_unit() as conn:
        count = conn.execute(
            "SELECT count(*) FROM event_outbox WHERE state='ready'"
        ).fetchone()[0]
        assert count == 1


def test_restore_resets_tokens_and_recovers_sync(setup, tmp_path):
    db, _, events, service, _ = setup
    service.import_bytes(ImportBytes(png("red"), "red.png"))
    claimed = events.claim("fixture")
    with db.write_unit() as conn:
        acked_id = events.append(
            conn, "other-op", "other", {}, recipients=("other",), held=False
        )
    events.eligible = lambda *_: True
    acked = events.claim("other")
    assert events.ack("other", acked_id, acked["token"])
    events.begin_sync("sync-1", "push")
    backup = tmp_path / "backup.db"
    db.backup_to(str(backup))
    target = MemeDB(tmp_path / "target.db")
    try:
        target.prepare_restore_source(str(backup))
        target.restore_from(str(backup))
        restored = EventStore(
            target,
            lambda topic: ["fixture"],
            eligible=lambda *_: True,
            clock=lambda: 100.0,
        )
        assert not restored.ack("fixture", claimed["event_id"], claimed["token"])
        new = restored.claim("fixture")
        assert new["event_id"] == claimed["event_id"]
        assert new["token"] != claimed["token"]
        assert restored.recover_interrupted_sync() == 1
        with target.write_unit() as conn:
            count = conn.execute("SELECT count(*) FROM operation_receipts").fetchone()[
                0
            ]
            assert count == 0
            row = conn.execute(
                "SELECT state,acked_token FROM event_deliveries WHERE event_id=?",
                (acked_id,),
            ).fetchone()
            assert (row["state"], row["acked_token"]) == ("acked", acked["token"])
    finally:
        target.close()
