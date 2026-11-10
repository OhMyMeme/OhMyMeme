class TriggerState:
    # 当前图库连接持有全部调度状态，与 outbox 共用同一事务原语。
    def __init__(self, database):
        self.database = database

    # 调度线程退出时释放本线程连接，不替代整个容器的排空。
    def close(self):
        self.database.close()

    # 全部声明在一次事务内绑定；冲突时不留下部分定义。
    def bind_definitions(self, entries):
        with self.database.write_unit() as conn:
            for key, entry in entries.items():
                row = conn.execute(
                    "SELECT * FROM plugin_trigger_state "
                    "WHERE plugin_id=? AND trigger_id=?",
                    key,
                ).fetchone()
                signature = (
                    entry["kind"],
                    entry["action"],
                    entry["topic"],
                    entry["interval"],
                )
                if row is None:
                    conn.execute(
                        "INSERT INTO plugin_trigger_state "
                        "(plugin_id,trigger_id,kind,action,topic,interval_seconds,"
                        "next_due,failures,disabled) VALUES(?,?,?,?,?,?,?,?,?)",
                        (*key, *signature, entry["due"], 0, 0),
                    )
                else:
                    actual = (
                        row["kind"],
                        row["action"],
                        row["topic"],
                        row["interval_seconds"],
                    )
                    if actual != signature:
                        raise ValueError("trigger_definition_changed")
                    entry["failures"] = row["failures"]
                    entry["disabled"] = bool(row["disabled"])
                    if entry["kind"] != "startup" or entry["failures"]:
                        entry["due"] = row["next_due"]

    # 仅返回已就绪事件的持久投递，不信任调用方提交的主题和 token。
    def delivery(self, plugin_id, event_id):
        with self.database.write_unit() as conn:
            row = conn.execute(
                "SELECT d.state,d.token,e.topic FROM event_deliveries d "
                "JOIN event_outbox e ON e.event_id=d.event_id "
                "WHERE d.plugin_id=? AND d.event_id=? AND e.state='ready'",
                (plugin_id, event_id),
            ).fetchone()
            return dict(row) if row is not None else None

    # 下一次运行和错误预算一起持久化，重启不清空失败状态。
    def save(self, key, due, failures, disabled):
        with self.database.write_unit() as conn:
            conn.execute(
                "UPDATE plugin_trigger_state SET next_due=?,failures=?,disabled=? "
                "WHERE plugin_id=? AND trigger_id=?",
                (due, failures, int(disabled), *key),
            )
