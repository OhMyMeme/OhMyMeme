import argparse
import json
import tempfile
from pathlib import Path

from ohmymeme_plugin_sdk import load_descriptor

from ohmymeme.core.plugins.isolated_runtime import IsolatedRuntime, Supervisor


def run_probe(runtime_root, package_root, action, work_root, arguments=None):
    # 仅执行显式临时原型输入，不查询用户图库或真实账号目录。
    work_root = Path(work_root)
    work_root.mkdir(parents=True, exist_ok=True)
    descriptor = load_descriptor(package_root)
    runtime = IsolatedRuntime(runtime_root)
    plan = runtime.resolve_descriptor(descriptor, package_root)
    supervisor = Supervisor(runtime)
    try:
        with tempfile.TemporaryDirectory(
            prefix="extension-probe-", dir=work_root
        ) as workspace:
            handle = supervisor.start(
                descriptor["id"], package_root, descriptor, "local-probe"
            )
            lease = handle.process_lease()
            try:
                result = handle.call(
                    "action.invoke",
                    {
                        "action": action,
                        "task_id": "local-probe",
                        "arguments": arguments or {},
                        "workspace": workspace,
                        "settings": {},
                        "secrets": {},
                    },
                    timeout=60,
                )
            finally:
                lease.release()
            return {
                "kind": "local-isolated-prototype",
                "release_verified": False,
                "runtime_root": str(Path(runtime_root).resolve()),
                "package_root": str(Path(package_root).resolve()),
                "payload_root": str(plan.payloadroot),
                "payload_digest": plan.digest,
                "result": result,
            }
    finally:
        supervisor.shutdown()


def main():
    # 命令行不隐式下载、安装、构建或寻找开发环境依赖。
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime-root", required=True)
    parser.add_argument("--package-root", required=True)
    parser.add_argument("--action", required=True)
    parser.add_argument("--work-root", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--arguments", default="{}")
    args = parser.parse_args()
    arguments = json.loads(args.arguments)
    if not isinstance(arguments, dict):
        parser.error("arguments must be an object")
    report = run_probe(
        args.runtime_root, args.package_root, args.action, args.work_root, arguments
    )
    output = Path(args.report)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
