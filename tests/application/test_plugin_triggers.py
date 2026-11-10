import pytest

from ohmymeme.adapters.sqlite.events import EventStore
from ohmymeme.adapters.sqlite.triggers import TriggerState
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.plugin.triggers import TriggerScheduler


@pytest.fixture
def db(tmp_path):
    database = MemeDB(tmp_path / "memes.db")
    yield database
    database.close()


def test_startup_interval_event_quota_retry_and_ack(db):
    clock = [0]
    started = []
    states = {}
    acked = []

    def start(plugin, action, event):
        task = len(started) + 1
        started.append((plugin, action, event))
        states[task] = "running"
        return task

    store = EventStore(db, lambda _: ["fixture"], eligible=lambda *_: True)
    with db.write_unit() as conn:
        event_id = store.append(
            conn, "op", "import.completed", {}, recipients=("fixture",), held=False
        )
    event = store.claim("fixture")
    scheduler = TriggerScheduler(
        start,
        lambda task: states[task],
        lambda plugin, event, token: (
            acked.append((plugin, event, token)) or store.ack(plugin, event, token)
        ),
        lambda task: None,
        state_store=TriggerState(db),
        clock=lambda: clock[0],
        max_active=1,
    )
    scheduler.register(
        "fixture",
        [
            {"id": "boot", "type": "startup", "action": "start"},
            {
                "id": "timer",
                "type": "interval",
                "interval_seconds": 10,
                "action": "periodic",
            },
            {
                "id": "events",
                "type": "event",
                "event": "import.completed",
                "action": "handle",
            },
        ],
        {"start": "task", "periodic": "task", "handle": "task"},
    )
    scheduler.enqueue("fixture", event)
    scheduler.enqueue("fixture", event)
    scheduler.tick()
    assert len(started) == 1 and started[0][1] == "start"
    clock[0] = 10
    scheduler.tick()
    assert len(started) == 1
    states[1] = "completed"
    scheduler.tick()
    assert started[1][1] == "periodic"
    states[2] = "failed"
    scheduler.tick()
    assert started[2][1] == "handle"
    states[3] = "completed"
    scheduler.tick()
    assert acked == [("fixture", event_id, event["token"])]
    clock[0] = 11
    scheduler.tick()
    assert started[3][1] == "periodic"


def test_timeout_requests_cancel_without_releasing_quota_before_drain(db):
    now = [0]
    states = {1: "running"}
    cancelled = []
    calls = []
    scheduler = TriggerScheduler(
        lambda *args: calls.append(args) or len(calls),
        lambda task: states[task],
        lambda *args: True,
        cancelled.append,
        state_store=TriggerState(db),
        clock=lambda: now[0],
        max_runtime=5,
    )
    scheduler.register(
        "fixture",
        [
            {"id": "a", "type": "startup", "action": "run"},
            {"id": "b", "type": "startup", "action": "run"},
        ],
        {"run": "task"},
    )
    scheduler.tick()
    now[0] = 6
    scheduler.tick()
    scheduler.tick()
    assert cancelled == [1]
    assert len(calls) == 1
    states[1] = "cancelled"
    scheduler.tick()
    assert len(calls) == 2


def test_trigger_requires_declared_task_and_disables_after_repeated_failures(db):
    now = [0]
    calls = []

    def fail(*args):
        calls.append(args)
        raise RuntimeError("offline")

    scheduler = TriggerScheduler(
        fail,
        lambda _: "running",
        lambda *args: True,
        lambda _: None,
        state_store=TriggerState(db),
        clock=lambda: now[0],
        max_failures=2,
    )
    trigger = [{"id": "boot", "type": "startup", "action": "run"}]
    with pytest.raises(ValueError, match="invalid_trigger"):
        scheduler.register("fixture", trigger, {"run": "request"})
    scheduler.register("fixture", trigger, {"run": "task"})
    scheduler.tick()
    scheduler.tick()
    assert len(calls) == 1
    now[0] = 1
    scheduler.tick()
    now[0] = 100
    scheduler.tick()
    assert len(calls) == 2


def test_interval_budget_survives_restart_and_resume(db):
    now = [0]
    calls = []
    declaration = [
        {"id": "timer", "type": "interval", "interval_seconds": 10, "action": "run"}
    ]

    def fail(*args):
        calls.append(args)
        raise RuntimeError("offline")

    def create():
        return TriggerScheduler(
            fail,
            lambda _: "running",
            lambda *args: True,
            lambda _: None,
            state_store=TriggerState(db),
            clock=lambda: now[0],
            max_failures=2,
        )

    first = create()
    first.register("fixture", declaration, {"run": "task"})
    now[0] = 100
    first.tick()
    assert len(calls) == 1
    second = create()
    second.register("fixture", declaration, {"run": "task"})
    second.tick()
    assert len(calls) == 1
    now[0] = 101
    second.tick()
    assert len(calls) == 2
    third = create()
    third.register("fixture", declaration, {"run": "task"})
    now[0] = 1000
    third.tick()
    assert len(calls) == 2
    third.resume("fixture", "timer")
    third.tick()
    assert len(calls) == 3


def test_acknowledged_event_cannot_be_enqueued_after_restart(db):
    store = EventStore(db, lambda _: ["fixture"], eligible=lambda *_: True)
    with db.write_unit() as conn:
        store.append(
            conn, "op", "import.completed", {}, recipients=("fixture",), held=False
        )
    event = store.claim("fixture")
    assert store.ack("fixture", event["event_id"], event["token"])
    scheduler = TriggerScheduler(
        lambda *args: 1,
        lambda _: "completed",
        store.ack,
        lambda _: None,
        state_store=TriggerState(db),
    )
    scheduler.register(
        "fixture",
        [
            {
                "id": "events",
                "type": "event",
                "event": "import.completed",
                "action": "run",
            }
        ],
        {"run": "task"},
    )
    assert scheduler.enqueue("fixture", event) is False


def test_stop_waits_for_real_task_drain(db):
    state = ["running"]
    cancelled = []
    scheduler = TriggerScheduler(
        lambda *args: 1,
        lambda _: state[0],
        lambda *args: True,
        cancelled.append,
        state_store=TriggerState(db),
    )
    scheduler.register(
        "fixture", [{"id": "boot", "type": "startup", "action": "run"}], {"run": "task"}
    )
    scheduler.tick()
    scheduler.stop()
    with pytest.raises(ValueError, match="not_drained"):
        scheduler.close()
    scheduler.tick()
    assert cancelled == [1]
    state[0] = "cancelled"
    scheduler.tick()
    scheduler.close()
