class EventDispatcher:
    # 存储和发送能力均由组合根注入；发送不在数据库事务内执行。
    def __init__(self, store, send):
        self.store = store
        self.send = send

    # 一次只派发一条已领取事件，确认仍由可信调用方负责。
    def deliver_one(self, plugin_id):
        event = self.store.claim(plugin_id)
        if event is None:
            return False
        self.send(plugin_id, event)
        return True
