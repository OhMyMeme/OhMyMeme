from ohmymeme.adapters.sqlite.events import EventStore
from ohmymeme.adapters.sqlite.triggers import TriggerState
from ohmymeme.adapters.sqlite.store import MemeDB
from ohmymeme.application.plugin.automation import Automation


class Host:
    def __init__(self, triggers):
        self.triggers = triggers
        self.calls = []
        self.pumped = []
        self.state = None
        self.events = None
        self.released = []
        self.authorized_actions = ["run"]

    def automation_snapshot(self):
        return [
            {
                "id": "fixture",
                "can_use": True,
                "generation": 3,
                "authorized_actions": self.authorized_actions,
                "authorized_events": ["import.completed", "sync.finished"],
                "descriptor": {
                    "triggers": self.triggers,
                    "actions": [{"id": "run", "execution": "task"}],
                },
            }
        ]

    def start_trigger(self, plugin, action, arguments, generation, topic):
        self.calls.append((plugin, action, arguments, generation, topic))
        return {"task_id": "task-1"}

    def task_settled_state(self, task):
        return self.state

    def cancel_task(self, task, force=False):
        pass

    def release_trigger_task(self, task):
        self.released.append(task)

    def pump_claimed_event(self, plugin, event):
        self.pumped.append((plugin, event))

    def ack_trigger_event(self, plugin, event_id, token, generation):
        return generation == 3 and self.events.ack(plugin, event_id, token)


def test_event_trigger_has_single_claim_and_ack_after_drain(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    host = Host(
        [
            {
                "id": "import",
                "type": "event",
                "event": "import.completed",
                "action": "run",
            }
        ]
    )
    events = EventStore(db, lambda _: ["fixture"], eligible=lambda *_: True)
    host.events = events
    try:
        with db.write_unit() as conn:
            events.append(
                conn,
                "op",
                "import.completed",
                {"count": 1},
                recipients=("fixture",),
                held=False,
            )
        automation = Automation(TriggerState(db), events, host)
        automation.tick()
        assert len(host.calls) == 1 and not host.pumped
        arguments = host.calls[0][2]
        assert "token" not in arguments["event"]
        automation.tick()
        with db.write_unit() as conn:
            state = conn.execute("SELECT state FROM event_deliveries").fetchone()[0]
            assert state == "inflight"
        host.state = "completed"
        automation.tick()
        assert host.released == ["task-1"]
        with db.write_unit() as conn:
            state = conn.execute("SELECT state FROM event_deliveries").fetchone()[0]
            assert state == "acked"
    finally:
        db.close()


def test_handler_gets_already_claimed_event(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    host = Host([])
    events = EventStore(db, lambda _: ["fixture"], eligible=lambda *_: True)
    host.events = events
    try:
        with db.write_unit() as conn:
            events.append(
                conn, "op", "sync.finished", {}, recipients=("fixture",), held=False
            )
        automation = Automation(TriggerState(db), events, host)
        automation.tick()
        assert len(host.pumped) == 1 and not host.calls
        assert events.claim("fixture") is None
    finally:
        db.close()


def test_unauthorized_event_trigger_never_falls_back_to_handler(tmp_path):
    db = MemeDB(tmp_path / "memes.db")
    host = Host(
        [
            {
                "id": "import",
                "type": "event",
                "event": "import.completed",
                "action": "run",
            }
        ]
    )
    host.authorized_actions = []
    events = EventStore(db, lambda _: ["fixture"], eligible=lambda *_: True)
    host.events = events
    try:
        with db.write_unit() as conn:
            events.append(
                conn, "op", "import.completed", {}, recipients=("fixture",), held=False
            )
        automation = Automation(TriggerState(db), events, host)
        automation.tick()
        assert not host.calls and not host.pumped
        with db.write_unit() as conn:
            state = conn.execute("SELECT state FROM event_deliveries").fetchone()[0]
            assert state != "acked"
    finally:
        db.close()
