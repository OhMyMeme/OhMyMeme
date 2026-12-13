import argparse
import json
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


# 所有构建和探针参数集中在唯一入口；实现留在职责模块。
def main(argv=None):
    parser = argparse.ArgumentParser(description="Plugin build and probe tools")
    commands = parser.add_subparsers(dest="command", required=True)
    runtime = commands.add_parser("runtime")
    runtime.add_argument("--local-prototype", action="store_true")
    for name in (
        "lock",
        "artifact",
        "sdk-root",
        "launcher-input",
        "uv-input",
        "out",
        "python-root",
        "python-version",
        "executable",
        "revision",
    ):
        runtime.add_argument("--" + name)
    runtime.add_argument("--stdlib-path", action="append")
    payload = commands.add_parser("payload")
    payload.add_argument("--local-prototype", action="store_true")
    for name in ("lock", "wheelhouse", "out", "source-root", "inventory"):
        payload.add_argument("--" + name)
    payload.add_argument("--payload-root", default="payload")
    payload.add_argument("--module-root", action="append", default=[])
    payload.add_argument("--index", action="append", default=[])
    package = commands.add_parser("package")
    package.add_argument("--plugin-root", required=True)
    package.add_argument(
        "--payload-root", help="materialized directory for payload mode"
    )
    package.add_argument("--target", action="append", default=[])
    package.add_argument("--out", required=True)
    inventory = commands.add_parser("inventory")
    inventory.add_argument("--repository", default=str(TOOLS.parents[1]))
    checks = commands.add_parser("checks")
    checks.add_argument("--repository", default=str(TOOLS.parents[1]))
    actions = checks.add_subparsers(dest="action", required=True)
    qa = actions.add_parser("qa")
    qa.add_argument("--plugin", required=True)
    qa.add_argument("--execute", action="store_true")
    pack = actions.add_parser("pack")
    pack.add_argument("--staging-root", required=True)
    pack.add_argument("--inputs-archive")
    pack.add_argument("--inputs-sha256")
    pack.add_argument("--revision")
    pack.add_argument("--target")
    pack.add_argument("--out", default="dist/plugins")
    probe = commands.add_parser("probe")
    probes = probe.add_subparsers(dest="probe_command", required=True)
    run = probes.add_parser("run")
    for name in ("runtime-root", "package-root", "work-root", "report"):
        run.add_argument("--" + name, required=True)
    run.add_argument("--action")
    run.add_argument("--lifecycle", action="store_true")
    run.add_argument("--arguments", default="{}")
    device = probes.add_parser("device")
    device.add_argument("--stage")
    device.add_argument("--work")
    device.add_argument("--only", default="")
    for flag in ("keep", "gui", "resume", "no-cdp"):
        device.add_argument("--" + flag, action="store_true")
    device.add_argument("--cdp-port", type=int, default=0)
    stage = commands.add_parser("stage")
    stages = stage.add_subparsers(dest="stage_command", required=True)
    for name in ("runtime", "launcher", "lock", "package", "all"):
        sub = stages.add_parser(name)
        sub.add_argument("--stage")
        if name == "runtime":
            sub.add_argument("--runtime-artifact", required=True)
            sub.add_argument("--sdk-root")
            sub.add_argument("--launcher")
            sub.add_argument("--force", action="store_true")
        elif name == "launcher":
            sub.add_argument("--out")
        elif name in ("lock", "package"):
            sub.add_argument("--plugin", required=True)
        else:
            sub.add_argument("--only", default="")
        if name in ("lock", "all"):
            sub.add_argument("--index")
    args = parser.parse_args(argv)

    def require(*names):
        missing = [
            "--" + name.replace("_", "-") for name in names if not getattr(args, name)
        ]
        if missing:
            parser.error("required arguments: " + ", ".join(missing))

    def reject(*names):
        unexpected = [
            "--" + name.replace("_", "-") for name in names if getattr(args, name)
        ]
        if unexpected:
            parser.error("arguments not valid for this mode: " + ", ".join(unexpected))

    stage_error = ()
    try:
        if args.command in ("runtime", "payload"):
            if args.local_prototype:
                from payload import prototype

                if args.command == "runtime":
                    reject("lock", "artifact", "launcher_input", "uv_input")
                    require(
                        "python_root",
                        "sdk_root",
                        "out",
                        "python_version",
                        "executable",
                        "stdlib_path",
                    )
                    result = prototype.materialize_runtime(
                        args.python_root,
                        args.sdk_root,
                        args.out,
                        args.python_version,
                        args.executable,
                        args.stdlib_path,
                        args.revision or "local-prototype",
                    )
                else:
                    reject("lock", "wheelhouse", "index")
                    if args.payload_root != "payload":
                        parser.error("--payload-root is not valid for local prototype")
                    require("source_root", "inventory", "out")
                    result = prototype.materialize_payload(
                        args.source_root, args.inventory, args.out, args.module_root
                    )
            else:
                if args.command == "runtime":
                    from payload import runtime as builder

                    reject(
                        "python_root",
                        "python_version",
                        "executable",
                        "stdlib_path",
                        "revision",
                    )
                    require("lock", "artifact", "sdk_root", "out")
                    extra_inputs = {"uv_input": args.uv_input} if args.uv_input else {}
                    result = builder.build_runtime(
                        args.lock,
                        args.artifact,
                        args.sdk_root,
                        args.out,
                        launcher_input=args.launcher_input,
                        **extra_inputs,
                    )
                else:
                    from payload import wheels as builder
                    from payload.common import read_build_lock

                    reject("source_root", "inventory", "module_root")
                    require("lock", "wheelhouse", "out")
                    if args.index:
                        from payload.wheels import fetch_wheelhouse

                        _, lock, _ = read_build_lock(args.lock, payload=True)
                        with tempfile.TemporaryDirectory(
                            prefix="plugin-wheels-"
                        ) as temporary:
                            wheelhouse = fetch_wheelhouse(
                                lock["wheels"],
                                args.wheelhouse,
                                args.index,
                                Path(temporary) / "wheels",
                            )
                            result = builder.build_payload(
                                args.lock, wheelhouse, args.out, args.payload_root
                            )
                    else:
                        result = builder.build_payload(
                            args.lock, args.wheelhouse, args.out, args.payload_root
                        )
        elif args.command == "package":
            from payload import package as packaging

            if len(args.target) != 1:
                parser.error("package needs exactly one --target")
            result = packaging.pack_extension(
                args.plugin_root, args.payload_root, args.target[0], args.out
            )
        elif args.command == "inventory":
            from inventory import inventory as get_inventory

            result = get_inventory(args.repository)
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
            return 0
        elif args.command == "checks":
            import checks as check

            if args.action == "qa":
                result = check.qa_plan(args.repository, args.plugin)
                if args.execute:
                    check.run_qa(result)
            else:
                if any(
                    value is not None
                    for value in (
                        args.inputs_archive,
                        args.inputs_sha256,
                        args.revision,
                    )
                ):
                    require(
                        "inputs_archive", "inputs_sha256", "revision", "staging_root"
                    )
                    check.prepare_staging(
                        args.repository,
                        args.staging_root,
                        args.target,
                        args.inputs_archive,
                        args.inputs_sha256,
                        args.revision,
                    )
                result = check.pack(
                    check.package_plan(args.repository, args.staging_root, args.target),
                    args.out,
                )
        elif args.command == "stage":
            import plugin_stage_windows as stage_lib

            stage_error = stage_lib.StageError
            stage_path = stage_lib.resolve_stage(
                str(stage_lib.DEFAULT_STAGE) if args.stage is None else args.stage
            )
            stage_path.mkdir(parents=True, exist_ok=True)
            if args.stage_command == "runtime":
                result = stage_lib.stage_runtime(
                    stage_path,
                    args.runtime_artifact,
                    str(stage_lib.SDK_ROOT) if args.sdk_root is None else args.sdk_root,
                    args.launcher,
                    args.force,
                )
            elif args.stage_command == "launcher":
                result = stage_lib.stage_launcher(stage_path, args.out)
            elif args.stage_command == "lock":
                index = stage_lib.DEFAULT_INDEX if args.index is None else args.index
                result = stage_lib.stage_lock(stage_path, args.plugin, index=index)
            elif args.stage_command == "package":
                result = stage_lib.stage_package(stage_path, args.plugin)
            else:
                index = stage_lib.DEFAULT_INDEX if args.index is None else args.index
                result = stage_lib.stage_all(stage_path, args.only, index=index)
        else:
            import probe as probe_lib

            args.command = args.probe_command
            if args.command == "run":
                return probe_lib._run_prototype(parser, args)
            if args.stage is None:
                args.stage = str(probe_lib.DEFAULT_STAGE)
            return probe_lib._run_device(parser, args)
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        zipfile.BadZipFile,
        tarfile.TarError,
        subprocess.CalledProcessError,
    ) as error:
        if isinstance(error, stage_error):
            message = error.reason + (": " + error.message if error.message else "")
            parser.exit(2, "stage_failed: " + message + "\n")
        prefix = (
            "build_required: "
            if args.command in ("runtime", "payload")
            and not str(error).startswith("build_required:")
            else ""
        )
        parser.exit(2, prefix + str(error) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
