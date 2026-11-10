import logging
import threading
import time

from .triggers import TriggerScheduler

logger = logging.getLogger(__name__)


class Automation:
    # 调度器只在本线程调用；宿主操作发生在数据库事务之外。
    def __init__(self, state_store, events, host, *, clock=time.time, interval=1):
        self._state_store = state_store
        self.events = events
        self.host = host
        self.interval = interval
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._failed = None
        self._registered = {}
        self.scheduler = TriggerScheduler(
            self._start_task,
            self._task_state,
            self._ack_trigger,
            lambda task: host.cancel_task(task, force=True),
            state_store=state_store,
            clock=clock,
        )

    # 只有桌面 run 显式调用才启动后台线程。
    def start(self):
        if self._thread is not None:
            raise RuntimeError("automation_already_started")
        self._thread = threading.Thread(target=self._run, name="plugin-automation")
        self._thread.start()

    def wake(self):
        self._wake.set()

    def request_stop(self):
        self._stop.set()
        self.wake()

    def join(self, timeout):
        thread = self._thread
        if thread is None:
            return True
        if thread is threading.current_thread():
            return False
        thread.join(timeout)
        return not thread.is_alive() and self._failed is None

    # 触发动作携带快照 generation，宿主在准入锁内重新校验。
    def _start_task(self, plugin_id, action_id, event):
        snapshot = self._registered.get(plugin_id)
        if snapshot is None:
            raise ValueError("plugin_unavailable")
        arguments = (
            {}
            if event is None
            else {
                "event": {
                    key: event[key]
                    for key in ("event_id", "topic", "occurred_at", "payload")
                }
            }
        )
        result = self.host.start_trigger(
            plugin_id,
            action_id,
            arguments,
            snapshot["generation"],
            None if event is None else event["topic"],
        )
        return result["task_id"]

    # 确认前复核原代次和当前授权，失败时保留未确认事件。
    def _ack_trigger(self, plugin_id, event_id, token):
        snapshot = self._registered.get(plugin_id)
        if snapshot is None:
            return False
        return self.host.ack_trigger_event(
            plugin_id, event_id, token, snapshot["generation"]
        )

    # 完整排空后解除宿主终态保留，不能在运行中回收任务。
    def _task_state(self, task_id):
        status = self.host.task_settled_state(task_id)
        if status in ("completed", "failed", "cancelled"):
            self.host.release_trigger_task(task_id)
        return status

    # 同一插件事件仅 claim 一次，再根据主题选择单一确认权威。
    def tick(self):
        rows = self.host.automation_snapshot()
        current = {}
        for row in rows:
            plugin_id = row["id"]
            if row.get("can_use") is not True:
                continue
            descriptor = row["descriptor"]
            authorized_actions = set(row.get("authorized_actions", []))
            authorized_events = set(row.get("authorized_events", []))
            actions = {
                a["id"]: a["execution"]
                for a in descriptor.get("actions", [])
                if a["id"] in authorized_actions
                and a.get("interaction", "none") == "none"
                and a.get("task", {}).get("concurrency", "single") == "single"
            }
            triggers = [
                item
                for item in descriptor.get("triggers", [])
                if item.get("action") in actions
                and (
                    item.get("type") != "event"
                    or item.get("event") in authorized_events
                )
            ]
            declared_topics = {
                item["event"]
                for item in descriptor.get("triggers", [])
                if item.get("type") == "event" and "event" in item
            }
            signature = (
                row["generation"],
                repr(triggers),
                repr(actions),
                tuple(sorted(authorized_events)),
                tuple(sorted(declared_topics)),
            )
            current[plugin_id] = signature
            previous = self._registered.get(plugin_id)
            if previous is None or previous["signature"] != signature:
                try:
                    self.scheduler.register(plugin_id, triggers, actions)
                except ValueError:
                    logger.warning("插件触发声明不可调度: %s", plugin_id)
                    continue
                self._registered[plugin_id] = {
                    "generation": row["generation"],
                    "signature": signature,
                    "event_topics": {
                        item["event"]
                        for item in triggers
                        if item.get("type") == "event"
                    },
                    "declared_topics": declared_topics,
                }
            registered = self._registered[plugin_id]
            if registered["signature"] != signature:
                continue
            try:
                event = self.events.claim(plugin_id)
                if event is None or not self.events.eligible(plugin_id, event["topic"]):
                    continue
                if event["topic"] in registered["event_topics"]:
                    self.scheduler.enqueue(plugin_id, event)
                elif event["topic"] not in registered["declared_topics"]:
                    self.host.pump_claimed_event(plugin_id, event)
            except Exception:
                logger.exception("插件事件投递失败: %s", plugin_id)
        for plugin_id in tuple(self._registered):
            if plugin_id in current:
                continue
            try:
                self.scheduler.register(plugin_id, [], {})
            except ValueError:
                continue
            del self._registered[plugin_id]
        self.scheduler.tick()

    # 停止后只检查资源排空，不再接收或发起任务。
    def _run(self):
        try:
            while not self._stop.is_set():
                try:
                    self.tick()
                except Exception:
                    logger.exception("插件自动化调度失败")
                self._wake.wait(self.interval)
                self._wake.clear()
            self.scheduler.stop()
            while self.scheduler.active:
                self.scheduler.tick()
                self._wake.wait(self.interval)
                self._wake.clear()
            self.scheduler.close()
        except Exception as error:
            self._failed = error
            logger.exception("插件自动化未能排空")
        finally:
            try:
                self._state_store.close()
            except Exception as error:
                self._failed = error
                logger.exception("插件自动化数据库连接未能关闭")
