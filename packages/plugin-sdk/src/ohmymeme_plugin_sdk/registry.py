from copy import deepcopy
from types import MappingProxyType

from .validation import validate_value


# 将显式声明列表固化为以 ID 寻址的快照。
def _declarations(items):
    if isinstance(items, (str, dict)):
        raise ValueError("declarations: expected collection")
    result = {}
    for item in items:
        row = {"id": item} if isinstance(item, str) else deepcopy(item)
        if not isinstance(row, dict):
            raise ValueError("declaration: expected ID or object")
        key = row.get("id")
        if not isinstance(key, str) or not key or key in result:
            raise ValueError("declaration: invalid or duplicate ID")
        result[key] = row
    return result


class Registrar:
    # 仅接受描述符已声明的动作和服务，不加载插件或查找对象属性。
    def __init__(self, actions, services=(), events=()):
        self._declared_actions = _declarations(actions)
        self._declared_services = _declarations(services)
        self._actions = {}
        self._services = {}
        self._declared_events = _declarations(events)
        self._events = {}
        self._frozen = False

    # 登记声明过的动作处理器。
    def action(self, action_id, handler):
        self._register(self._declared_actions, self._actions, action_id, handler)

    # 登记声明过的服务工厂。
    def service(self, service_id, factory):
        self._register(self._declared_services, self._services, service_id, factory)

    # 只允许声明过的事件主题注册处理器。
    def event(self, event_id, handler):
        self._register(self._declared_events, self._events, event_id, handler)

    # 拒绝重复、未知及冻结后的注册。
    def _register(self, declarations, bindings, key, handler):
        if self._frozen:
            raise ValueError("registrar: frozen")
        if key not in declarations or key in bindings or not callable(handler):
            raise ValueError("registration: undeclared, duplicate or not callable")
        bindings[key] = handler

    # 注册集合必须与描述符完全匹配，成功后不再允许修改。
    def freeze(self):
        if set(self._actions) != set(self._declared_actions):
            raise ValueError("registrar: action registration incomplete")
        if set(self._services) != set(self._declared_services):
            raise ValueError("registrar: service registration incomplete")
        if set(self._events) != set(self._declared_events):
            raise ValueError("registrar: event registration incomplete")
        self._actions = MappingProxyType(dict(self._actions))
        self._services = MappingProxyType(dict(self._services))
        self._events = MappingProxyType(dict(self._events))
        self._frozen = True
        return self

    # 只从冻结映射取处理器，完整 schema 声明启用输入和输出校验。
    def dispatch(self, action_id, context, arguments):
        handler, spec = self._resolve(
            self._actions, self._declared_actions, action_id
        )
        if "input_schema" in spec:
            validate_value(arguments, spec["input_schema"])
        result = handler(context, deepcopy(arguments))
        if "result_schema" in spec:
            validate_value(result, spec["result_schema"])
        return result

    # 服务仅由冻结工厂创建，服务方法协议由对应 runtime 消费。
    def open_service(self, service_id, context, arguments):
        factory, spec = self._resolve(
            self._services, self._declared_services, service_id
        )
        if "open_schema" in spec:
            validate_value(arguments, spec["open_schema"])
        return factory(context, deepcopy(arguments))

    def deliver_event(self, event_id, event):
        handler, _ = self._resolve(self._events, self._declared_events, event_id)
        return handler(deepcopy(event))

    # 未冻结或未知 ID 都拒绝，不回退任意 getattr。
    def _resolve(self, bindings, declarations, key):
        if not self._frozen:
            raise ValueError("registrar: not frozen")
        if key not in bindings:
            raise ValueError("registrar: unknown ID")
        return bindings[key], declarations[key]
