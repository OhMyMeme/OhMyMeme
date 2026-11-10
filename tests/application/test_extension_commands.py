from types import SimpleNamespace

import pytest

from ohmymeme.application.plugin.commands import CommandRegistry


# 模拟宿主子作用域，不依赖真实 worker 或插件。
def test_command_chain_and_admission():
    def descriptor(dependencies=(), commands=()):
        return {
            "extension_dependencies": list(dependencies),
            "contributes": [{"commands": list(commands)}],
            "actions": [
                {
                    "id": "run",
                    "execution": "request",
                    "input_schema": {"type": "object"},
                }
            ],
        }

    rows = {
        "a": {
            "can_use": True,
            "generation": 1,
            "version": "1.0.0",
            "descriptor": descriptor([{"id": "b", "version": ">=1.0,<2.0"}]),
        },
        "b": {
            "can_use": True,
            "generation": 2,
            "version": "1.1.0",
            "descriptor": descriptor(
                [{"id": "a", "version": ">=1.0"}], [{"id": "do", "action": "run"}]
            ),
        },
    }
    checked = []

    def invoke(provider, action, args, parent, chain, *, expected):
        assert expected == {
            "caller_generation": 1,
            "target_generation": 2,
            "target_version": "1.1.0",
            "command_id": "do",
        }
        child = SimpleNamespace(plugin_id=provider, generation=2, command_chain=chain)
        with pytest.raises(ValueError, match="command_cycle"):
            registry.invoke(child, "a:do", {})
        return {"provider": provider, "action": action, "args": args}

    registry = CommandRegistry(
        rows.get, lambda *args: checked.append(args), invoke, True
    )
    scope = SimpleNamespace(plugin_id="a", generation=1, command_chain=("a",))
    assert registry.invoke(scope, "b:do", {"x": 1})["provider"] == "b"
    assert len(checked) == 1
    rows["b"]["version"] = "2.0.0"
    with pytest.raises(ValueError, match="command_dependency_unsatisfied"):
        registry.invoke(scope, "b:do", {})
    rows["b"]["can_use"] = False
    with pytest.raises(ValueError, match="unsupported_command"):
        registry.invoke(scope, "b:do", {})
    rows["a"]["generation"] = 3
    with pytest.raises(ValueError, match="inactive_task"):
        registry.invoke(scope, "b:do", {})
    with pytest.raises(ValueError, match="unsupported_command"):
        CommandRegistry(rows.get, lambda *a: None, invoke).invoke(scope, "b:do", {})


# 缺失结构化依赖、重复命令与撤销授权均不能触发目标动作。
def test_command_rejects_invalid_dependencies_and_authorization():
    caller = {
        "can_use": True,
        "generation": 1,
        "version": "1.0.0",
        "descriptor": {"extension_dependencies": ["b"]},
    }
    target = {
        "can_use": True,
        "generation": 2,
        "version": "1.0.0",
        "descriptor": {
            "actions": [
                {"id": "run", "execution": "task", "input_schema": {"type": "object"}}
            ],
            "contributes": [{"commands": [{"id": "go", "action": "run"}]}],
        },
    }
    rows = {"a": caller, "b": target}
    invoked = []
    scope = SimpleNamespace(plugin_id="a", generation=1, command_chain=("a",))
    registry = CommandRegistry(
        rows.get, lambda *a: None, lambda *a, **kw: invoked.append(a), True
    )
    with pytest.raises(ValueError, match="command_dependency_unsatisfied"):
        registry.invoke(scope, "b:go", {})
    caller["descriptor"]["extension_dependencies"] = [{"id": "b", "version": ">=1"}]
    target["descriptor"]["contributes"].append(
        {"commands": [{"id": "go", "action": "run"}]}
    )
    with pytest.raises(ValueError, match="unsupported_command"):
        registry.invoke(scope, "b:go", {})
    target["descriptor"]["contributes"].pop()

    def deny(*args):
        raise ValueError("permission_denied:grant")

    registry.authorize = deny
    with pytest.raises(ValueError, match="permission_denied"):
        registry.invoke(scope, "b:go", {})
    assert invoked == []


# task 类型直接返回宿主任务快照，不等待后台完成。
def test_task_command_returns_snapshot_and_depth_is_bounded():
    rows = {
        "a": {
            "can_use": True,
            "generation": 1,
            "version": "1.0",
            "descriptor": {"extension_dependencies": [{"id": "b", "version": ">=1"}]},
        },
        "b": {
            "can_use": True,
            "generation": 2,
            "version": "1.0",
            "descriptor": {
                "actions": [
                    {
                        "id": "run",
                        "execution": "task",
                        "input_schema": {"type": "object"},
                    }
                ],
                "contributes": [{"commands": [{"id": "go", "action": "run"}]}],
            },
        },
    }
    scope = SimpleNamespace(plugin_id="a", generation=1, command_chain=("a",))
    result = {"task_id": "opaque", "state": "running"}
    registry = CommandRegistry(
        rows.get, lambda *a: None, lambda *a, **kw: result, True, max_depth=2
    )
    assert registry.invoke(scope, "b:go", {}) is result
    registry.max_depth = 1
    with pytest.raises(ValueError, match="command_cycle"):
        registry.invoke(scope, "b:go", {})
