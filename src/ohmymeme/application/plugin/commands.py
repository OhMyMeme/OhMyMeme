from copy import deepcopy

from ohmymeme_plugin_sdk.descriptor import host_api_matches
from ohmymeme_plugin_sdk.validation import validate_json, validate_value


class CommandRegistry:
    # 所有执行及身份数据均由宿主注入；注册表不持有 worker 或全局锁。
    def __init__(self, snapshot, authorize, invoke_target, enabled=False, max_depth=8):
        if not all(callable(item) for item in (snapshot, authorize, invoke_target)):
            raise ValueError("invalid_command_bindings")
        if type(max_depth) is not int or max_depth < 1:
            raise ValueError("invalid_command_depth")
        self.snapshot = snapshot
        self.authorize = authorize
        self.invoke_target = invoke_target
        self.enabled = enabled is True
        self.max_depth = max_depth

    # 命令标识只接受明确 provider:command，不按名称猜测目标。
    def invoke(self, caller_scope, command, arguments):
        if not self.enabled:
            raise ValueError("unsupported_command")
        if not isinstance(command, str) or command.count(":") != 1:
            raise ValueError("unsupported_command")
        provider, command_id = command.split(":")
        if not provider or not command_id or type(arguments) is not dict:
            raise ValueError("unsupported_command")
        validate_json(arguments)
        caller_id = caller_scope.plugin_id
        chain = caller_scope.command_chain
        if (
            not isinstance(chain, tuple)
            or not chain
            or chain[-1] != caller_id
            or len(set(chain)) != len(chain)
        ):
            raise ValueError("invalid_command_scope")
        if provider in chain or len(chain) >= self.max_depth:
            raise ValueError("command_cycle")
        caller = self.snapshot(caller_id)
        target = self.snapshot(provider)
        if (
            not isinstance(caller, dict)
            or caller.get("can_use") is not True
            or caller.get("generation") != caller_scope.generation
        ):
            raise ValueError("inactive_task")
        if not isinstance(target, dict) or target.get("can_use") is not True:
            raise ValueError("unsupported_command")
        descriptor = caller.get("descriptor", {})
        dependencies = descriptor.get("extension_dependencies", [])
        dependency = next(
            (
                item
                for item in dependencies
                if isinstance(item, dict) and item.get("id") == provider
            ),
            None,
        )
        if (
            dependency is None
            or not isinstance(dependency.get("version"), str)
            or not isinstance(target.get("version"), str)
            or not host_api_matches(dependency["version"], target["version"])
        ):
            raise ValueError("command_dependency_unsatisfied")
        target_descriptor = target.get("descriptor", {})
        commands = [
            item
            for contribution in target_descriptor.get("contributes", [])
            for item in contribution.get("commands", [])
            if item.get("id") == command_id
        ]
        if len(commands) != 1:
            raise ValueError("unsupported_command")
        action = next(
            (
                item
                for item in target_descriptor.get("actions", [])
                if item.get("id") == commands[0].get("action")
            ),
            None,
        )
        if action is None:
            raise ValueError("unsupported_command")
        validated = validate_value(deepcopy(arguments), action["input_schema"])
        self.authorize(caller_scope, target, action)
        expected = {
            "caller_generation": caller_scope.generation,
            "target_generation": target.get("generation"),
            "target_version": target["version"],
            "command_id": command_id,
        }
        return self.invoke_target(
            provider,
            action["id"],
            validated,
            caller_scope,
            chain + (provider,),
            expected=expected,
        )
