import time

from ohmymeme.ports.triggers import TriggerStatePort


class TriggerScheduler:
    # 调度器只接收已校验且已授权的声明；启动和查询任务均由宿主注入。
    def __init__(
        self,
        start_task,
        task_state,
        ack_event,
        cancel_task,
        *,
        state_store: TriggerStatePort,
        clock=time.time,
        max_runtime=3600,
        max_active=1,
        max_pending=1000,
        retry_base=1,
        retry_max=60,
        max_failures=5,
    ):
        if (
            max_active < 1
            or retry_base <= 0
            or retry_max < retry_base
            or max_failures < 1
            or max_pending < 1
            or max_runtime <= 0
        ):
            raise ValueError("invalid_trigger_quota")
        self.start_task = start_task
        self.task_state = task_state
        self.ack_event = ack_event
        self.cancel_task = cancel_task
        self.state_store = state_store
        self.max_runtime = max_runtime
        self.clock = clock
        self.max_active = max_active
        self.max_pending = max_pending
        self.retry_base = retry_base
        self.retry_max = retry_max
        self.max_failures = max_failures
        self.entries = {}
        self.active = {}
        self.startup_seen = set()
        self.accepting = True

    # 停止只请求取消；active 保留直到 task_state 报告真实排空。
    def stop(self):
        self.accepting = False
        for run in self.active.values():
            if not run["cancel_requested"]:
                self.cancel_task(run["task"])
                run["cancel_requested"] = True

    def start(self):
        self.accepting = True

    def close(self):
        if self.active:
            raise ValueError("trigger_tasks_not_drained")
        self.accepting = False

    # 替换单插件的声明；旧任务未排空时不能覆盖其调度状态。
    def register(self, plugin_id, declarations, actions):
        if any(key[0] == plugin_id for key in self.active):
            raise ValueError("plugin_busy")
        prepared = {}
        event_topics = set()
        now = self.clock()
        for item in declarations:
            trigger_id = item.get("id")
            action, kind = item.get("action"), item.get("type")
            if not all(isinstance(x, str) and x for x in (trigger_id, action, kind)):
                raise ValueError("invalid_trigger")
            if actions.get(action) != "task" or kind not in (
                "startup",
                "interval",
                "event",
            ):
                raise ValueError("invalid_trigger")
            interval = item.get("interval_seconds")
            topic = item.get("event")
            if kind == "interval" and (type(interval) is not int or interval < 1):
                raise ValueError("invalid_trigger_interval")
            if kind == "event" and (not isinstance(topic, str) or not topic):
                raise ValueError("invalid_trigger_event")
            if kind == "event":
                if topic in event_topics:
                    raise ValueError("duplicate_event_trigger")
                event_topics.add(topic)
            key = (plugin_id, trigger_id)
            if key in prepared:
                raise ValueError("duplicate_trigger")
            prepared[key] = {
                "action": action,
                "kind": kind,
                "interval": interval,
                "topic": topic,
                "due": (
                    now
                    if kind == "startup"
                    else now + interval if kind == "interval" else None
                ),
                "failures": 0,
                "disabled": False,
                "events": {},
            }
        self.state_store.bind_definitions(prepared)
        for key, entry in prepared.items():
            if entry["kind"] == "startup" and key in self.startup_seen:
                entry["due"] = None
        self.entries = {k: v for k, v in self.entries.items() if k[0] != plugin_id}
        self.entries.update(prepared)

    # 重复 event_id 只保留一次；token 更新允许超时重投后继续确认。
    def enqueue(self, plugin_id, event):
        event_id = event["event_id"]
        delivery = self.state_store.delivery(plugin_id, event_id)
        if delivery is None or delivery["state"] != "inflight":
            return False
        if delivery["token"] != event["token"] or delivery["topic"] != event["topic"]:
            return False
        for (owner, _), entry in self.entries.items():
            if owner != plugin_id or entry["kind"] != "event":
                continue
            if entry["topic"] != event["topic"]:
                continue
            if (
                event_id not in entry["events"]
                and len(entry["events"]) >= self.max_pending
            ):
                raise ValueError("trigger_quota_exceeded")
            entry["events"][event_id] = event
        return True

    # 保持下一次运行和错误预算跨进程稳定。
    def _persist(self, key, entry):
        self.state_store.save(key, entry["due"], entry["failures"], entry["disabled"])

    # 显式恢复被停用的触发器，不中断仍在运行的任务。
    def resume(self, plugin_id, trigger_id):
        key = (plugin_id, trigger_id)
        if key in self.active:
            raise ValueError("plugin_busy")
        entry = self.entries[key]
        entry["disabled"] = False
        entry["failures"] = 0
        entry["due"] = self.clock()
        self._persist(key, entry)

    # 失败只安排退避，不把取消请求误当作任务已排空。
    def _failed(self, key, entry, now):
        entry["failures"] += 1
        if entry["failures"] >= self.max_failures:
            entry["disabled"] = True
            self._persist(key, entry)
            return
        delay = min(
            self.retry_max, self.retry_base * 2 ** min(entry["failures"] - 1, 20)
        )
        entry["due"] = now + delay
        self._persist(key, entry)

    def tick(self):
        now = self.clock()
        for key, run in list(self.active.items()):
            status = self.task_state(run["task"])
            if status not in ("completed", "failed", "cancelled"):
                if now >= run["deadline"] and not run["cancel_requested"]:
                    self.cancel_task(run["task"])
                    run["cancel_requested"] = True
                continue
            entry = self.entries[key]
            del self.active[key]
            if status != "completed":
                if not self.accepting and run["cancel_requested"]:
                    if entry["kind"] == "startup":
                        entry["due"] = None
                        self._persist(key, entry)
                    continue
                self._failed(key, entry, now)
                continue
            event = run["event"]
            if event is not None:
                latest = entry["events"].get(event["event_id"], event)
                if not self.ack_event(key[0], latest["event_id"], latest["token"]):
                    self._failed(key, entry, now)
                    continue
                entry["events"].pop(event["event_id"], None)
                entry["due"] = None
            elif entry["kind"] == "interval":
                entry["due"] = now + entry["interval"]
            else:
                entry["due"] = None
            entry["failures"] = 0
            self._persist(key, entry)
        if not self.accepting:
            return
        for key, entry in self.entries.items():
            if key in self.active or entry["disabled"]:
                continue
            if entry["kind"] == "startup" and key in self.startup_seen:
                continue
            if sum(1 for owner, _ in self.active if owner == key[0]) >= self.max_active:
                continue
            if entry["due"] is not None and entry["due"] > now:
                continue
            event = next(iter(entry["events"].values()), None)
            if entry["kind"] == "event" and event is None:
                continue
            if entry["kind"] != "event" and entry["due"] is None:
                continue
            try:
                task = self.start_task(key[0], entry["action"], event)
                if task is None:
                    raise RuntimeError("trigger_start_failed")
                self.active[key] = {
                    "task": task,
                    "event": event,
                    "deadline": now + self.max_runtime,
                    "cancel_requested": False,
                }
                if entry["kind"] == "startup":
                    self.startup_seen.add(key)
            except Exception:
                self._failed(key, entry, now)
