# 插件侧唯一工具入口；只分派到同目录的具名模块，不重写其业务逻辑。

import argparse
import importlib
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

# 子命令到模块前缀参数的映射；本地原型复用具名 runtime/payload 命令。
COMMANDS = {
    "runtime": ("plugin_payload_build", "runtime"),
    "payload": ("plugin_payload_build", "payload"),
    "package": ("plugin_extension_package", None),
    "inventory": ("plugin_inventory", None),
    "checks": ("plugin_checks", None),
    "probe": ("probe", None),
}
PROTOTYPE = "plugin_runtime_materialize"
PROTOTYPE_FLAG = "--local-prototype"


# 保持原模块 CLI 参数不变，入口只做命令选择与转发。
def dispatch(command, arguments):
    if command in ("runtime", "payload") and PROTOTYPE_FLAG in arguments:
        arguments = [value for value in arguments if value != PROTOTYPE_FLAG]
        module = importlib.import_module(PROTOTYPE)
        return module.main([command, *arguments])
    module_name, prefix = COMMANDS[command]
    module = importlib.import_module(module_name)
    return module.main(arguments if prefix is None else [prefix, *arguments])


# 未识别的参数由下游模块自己报告，入口不重复声明业务参数。
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Plugin tooling entry point (payloads, packages, probes)"
    )
    parser.add_argument("command", choices=sorted(COMMANDS))
    parser.add_argument(
        "arguments",
        nargs=argparse.REMAINDER,
        help="forwarded to the selected tool",
    )
    arguments = parser.parse_args(argv)
    result = dispatch(arguments.command, list(arguments.arguments))
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
