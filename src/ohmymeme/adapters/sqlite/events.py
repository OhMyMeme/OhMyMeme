import json
import time
import uuid

from ohmymeme.domain.errors import EventQueueFull


class EventStore:
    # 收件人由宿主的启用、声明与授权快照提供，不按品牌推断。
    def __init__(
        self, database, subscribers, *, eligible=None, clock=time.time, queue_limit=1000
    ):
        if queue_limit < 1:
            raise ValueError("invalid_event_queue_limit")
        self.database = database
        self.subscribers = subscribers
        self.eligible = eligible or (lambda _plugin_id, _topic: False)
        self.clock = clock
        self.queue_limit = queue_limit

    # 与业务元数据共用当前连接；任一收件人满时整个业务事务回滚。
    def recipients(self, topic):
        recipients = tuple(dict.fromkeys(self.subscribers(topic)))
        if any(not isinstance(item, str) or not item for item in recipients):
            raise ValueError("invalid_event_recipient")
        return recipients

    def append(self, conn, operation_id, topic, payload, *, recipients, held=True):
        if not recipients:
            return None
        for plugin_id in recipients:
            count = conn.execute(
                "SELECT COUNT(*) FROM event_deliveries "
                "WHERE plugin_id=? AND state!='acked'",
                (plugin_id,),
            ).fetchone()[0]
            if count >= self.queue_limit:
                raise EventQueueFull("plugin_slow:" + plugin_id)
        event_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO event_outbox(event_id,topic,occurred_at,payload,"
            "operation_id,state) VALUES(?,?,?,?,?,?)",
            (
                event_id,
                topic,
                self.clock(),
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                operation_id,
                "held" if held else "ready",
            ),
        )
        conn.executemany(
            "INSERT INTO event_deliveries(event_id,plugin_id,state) "
            "VALUES(?,?,'pending')",
            ((event_id, plugin_id) for plugin_id in recipients),
        )
        return event_id

    # 只 claim 一条，事务退出后调用方才能访问 worker。
    def claim(self, plugin_id, timeout=60):
        now = self.clock()
        with self.database.write_unit() as conn:
            row = conn.execute(
                "SELECT e.event_id,e.topic,e.occurred_at,e.payload,d.state,d.deadline "
                "FROM event_outbox e JOIN event_deliveries d ON d.event_id=e.event_id "
                "WHERE d.plugin_id=? AND d.state!='acked' AND e.state='ready' "
                "ORDER BY e.seq LIMIT 1",
                (plugin_id,),
            ).fetchone()
            if row is None or (row["state"] == "inflight" and row["deadline"] > now):
                return None
            event_id, topic = row["event_id"], row["topic"]
        if not self.eligible(plugin_id, topic):
            return None
        with self.database.write_unit() as conn:
            row = conn.execute(
                "SELECT e.event_id,e.topic,e.occurred_at,e.payload,d.state,d.deadline "
                "FROM event_outbox e JOIN event_deliveries d ON d.event_id=e.event_id "
                "WHERE d.plugin_id=? AND e.event_id=? AND e.state='ready' "
                "AND d.state!='acked'",
                (plugin_id, event_id),
            ).fetchone()
            if row is None or (row["state"] == "inflight" and row["deadline"] > now):
                return None
            token = str(uuid.uuid4())
            conn.execute(
                "UPDATE event_deliveries SET state='inflight',token=?,deadline=?,"
                "attempts=attempts+1 WHERE event_id=? AND plugin_id=?",
                (token, now + timeout, row["event_id"], plugin_id),
            )
            return {
                "event_id": row["event_id"],
                "topic": row["topic"],
                "occurred_at": row["occurred_at"],
                "payload": json.loads(row["payload"]),
                "token": token,
            }

    # plugin_id 必须由受信通道提供，而不是从插件消息体读取。
    def ack(self, plugin_id, event_id, token):
        with self.database.write_unit() as conn:
            return self.ack_in_unit(conn, plugin_id, event_id, token)

    # 宿主在同一事务内复核当前投递主题，不能接受插件自报主题。
    def delivery_topic(self, conn, plugin_id, event_id):
        row = conn.execute(
            "SELECT e.topic FROM event_outbox e JOIN event_deliveries d "
            "ON d.event_id=e.event_id WHERE d.plugin_id=? AND e.event_id=?",
            (plugin_id, event_id),
        ).fetchone()
        return row["topic"] if row is not None else None

    # 调用方持有事务和资格锁；只确认本次 token，重复确认保持幂等。
    def ack_in_unit(self, conn, plugin_id, event_id, token):
        row = conn.execute(
            "SELECT state,token,acked_token FROM event_deliveries "
            "WHERE plugin_id=? AND event_id=?",
            (plugin_id, event_id),
        ).fetchone()
        if row is None:
            return False
        if row["state"] == "acked":
            return row["acked_token"] == token
        if row["state"] != "inflight" or row["token"] != token:
            return False
        conn.execute(
            "UPDATE event_deliveries SET state='acked',acked_token=?,"
            "token=NULL,deadline=NULL WHERE plugin_id=? AND event_id=?",
            (token, plugin_id, event_id),
        )
        return True

    # 清理只删除所有收件人都已确认的事件。
    def prune_acked(self):
        with self.database.write_unit() as conn:
            return conn.execute(
                "DELETE FROM event_outbox WHERE NOT EXISTS (SELECT 1 FROM "
                "event_deliveries d WHERE d.event_id=event_outbox.event_id "
                "AND d.state!='acked') AND state='ready'"
            ).rowcount

    # 远端写开始前预留不可丢弃的终态事件容量。
    def begin_sync(self, operation_id, kind):
        recipients = self.recipients("sync.finished")
        with self.database.write_unit() as conn:
            conn.execute(
                "INSERT INTO operation_receipts(operation_id,kind,state) "
                "VALUES(?,?,'running')",
                (operation_id, "sync." + kind),
            )
            self.append(
                conn,
                operation_id,
                "sync.finished",
                {},
                recipients=recipients,
            )

    # 终态与已预留事件同事务提交，重复执行不生成新事件。
    def finish_sync(self, operation_id, status):
        with self.database.write_unit() as conn:
            row = conn.execute(
                "SELECT kind FROM operation_receipts WHERE operation_id=?",
                (operation_id,),
            ).fetchone()
            if row is None:
                return False
            payload = {
                "operation_id": operation_id,
                "kind": row["kind"][5:],
                "status": status,
            }
            if status == "interrupted":
                payload["remote_outcome"] = "unknown"
            conn.execute(
                "UPDATE event_outbox SET state='ready',payload=? "
                "WHERE operation_id=? AND topic='sync.finished' AND state='held'",
                (json.dumps(payload, separators=(",", ":")), operation_id),
            )
            conn.execute(
                "DELETE FROM operation_receipts WHERE operation_id=?", (operation_id,)
            )
            return True

    # 仅启动恢复阶段调用，不重做远端写入。
    def recover_interrupted_sync(self):
        with self.database.write_unit() as conn:
            rows = conn.execute(
                "SELECT operation_id FROM operation_receipts "
                "WHERE kind LIKE 'sync.%' "
                "AND state IN ('running','interrupted_pending')"
            ).fetchall()
        for row in rows:
            self.finish_sync(row["operation_id"], "interrupted")
        return len(rows)
