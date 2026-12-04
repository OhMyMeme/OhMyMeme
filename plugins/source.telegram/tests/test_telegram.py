import ast
import hashlib
import io
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(REPO / "packages/plugin-sdk/src"))

import ohmymeme_plugin_telegram as tg  # noqa: E402
from ohmymeme_plugin_sdk import (  # noqa: E402
    PluginContext,
    Registrar,
    TaskCancelled,
    ValidationError,
    apply_defaults,
    load_descriptor,
    validate_value,
)
from ohmymeme_plugin_sdk.worker import WorkerContext  # noqa: E402


class GrantSettings(dict):
    def __init__(self, values=None):
        super().__init__()
        self.grants = {}
        self.update(values or {})

    def __setitem__(self, key, value):
        if key in ("tdata_path", "ffmpeg_path") and value and Path(value).is_absolute():
            token = "fixture-" + key + "-" + str(len(self.grants))
            self.grants[token] = (value, "read" if key == "tdata_path" else "execute")
            value = token
        super().__setitem__(key, value)


class FakeContext(PluginContext):
    # 模拟公共上下文，不导入任何宿主实现。
    def __init__(self, workspace, settings=None, cancelled=None):
        self.calls = []
        self.events = []
        self.workspace = Path(workspace)
        self.settings = GrantSettings(settings)
        self.paths = []
        self.on_import = None
        super().__init__(
            "fixture-task",
            self.dispatch,
            report=self.events.append,
            cancelled=cancelled,
            uses=("library.import@1", "dialog@1", "config@1", "resource@1"),
        )

    def dispatch(self, service, method, arguments, timeout=None):
        # 用明确的方法形状模拟图库、对话框和插件配置。
        self.calls.append((service, method, arguments))
        if service == "dialog@1":
            if not self.paths:
                return {"grants": []}
            token = "selected-" + str(len(self.settings.grants))
            self.settings.grants[token] = (self.paths[0], arguments["mode"])
            return {"grants": [{"grant_id": token, "display_path": self.paths[0]}]}
        if service == "resource@1":
            path, mode = self.settings.grants[arguments["grant_id"]]
            assert method == "path.resolve" and arguments["mode"] == mode
            return {"path": path}
        if service == "config@1":
            self.settings.update(arguments["patch"])
            return dict(self.settings)
        if self.on_import:
            self.on_import(arguments["items"])
        return {"imported_ids": [101], "rejected": 0}


class DummyProc:
    # Popen 生命周期桩，绝不创建真实进程。
    def __init__(self, ret=0, raised=None):
        self.ret = ret
        self.raised = raised
        self.returncode = None
        self.killed = False
        self.waited = False
        self.terminated = False

    def poll(self):
        return self.returncode

    def communicate(self, timeout=None):
        if self.raised:
            raise self.raised
        self.returncode = self.ret
        return b"", b""

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        self.waited = True
        return self.returncode


class FixtureChannel:
    # 使用真实 WorkerContext 封装，只将 IPC 对端替换为内存桩。
    def __init__(self, settings):
        self.settings = deepcopy(settings)
        self.calls = []
        self.notifications = []
        self.items = []
        self.on_import = None
        self.on_notify = None
        self.import_result = None

    def call(self, method, params, timeout=None):
        self.calls.append((method, params))
        if params["service"] == "config@1":
            self.settings.update(params["arguments"]["patch"])
            return deepcopy(dict(self.settings))
        if params["service"] == "resource@1":
            path, mode = self.settings.grants[params["arguments"]["grant_id"]]
            assert params["arguments"]["mode"] == mode
            return {"path": path}
        if params["service"] != "library.import@1":
            raise AssertionError("unexpected service")
        items = params["arguments"]["items"]
        start = len(self.items)
        self.items.extend(items)
        if self.on_import:
            self.on_import(items)
        if self.import_result is not None:
            return self.import_result
        return {
            "imported_ids": list(range(start + 1, len(self.items) + 1)),
            "rejected": 0,
        }

    def notify(self, method, params):
        self.notifications.append((method, params))
        if self.on_notify:
            self.on_notify(method, params)


class TestTelegram(unittest.TestCase):
    def setUp(self):
        # 所有文件仅为本次单元生成的隔离假数据。
        temp_root = Path(tempfile.gettempdir()) / "opencode"
        self.temporary = tempfile.TemporaryDirectory(
            prefix="telegram-unit-", dir=temp_root if temp_root.is_dir() else None
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.provider = tg.create_plugin()
        self.context = FakeContext(self.workspace)

    def fixture_tdata(self, magic=b"TDF$", webm=False):
        # 构造假账号布局，密钥与解密通过 mock 注入。
        source = self.root / "tdata"
        cache = source / "user_data/cache"
        cache.mkdir(parents=True)
        (source / "key_datas").write_bytes(b"fixture-key")
        (cache / "fake").write_bytes(magic + b"fixture")
        self.context.settings["tdata_path"] = str(source)
        self.context.settings["convert_webm"] = webm
        return source

    def registrar(self):
        # 每次按当前描述符建立真实输入、结果校验边界。
        descriptor = load_descriptor(ROOT)
        registrar = Registrar(descriptor["actions"], descriptor["services"])
        self.provider.register(registrar)
        return registrar.freeze()

    def worker_context(self, channel, task_id="task-one", event=None, uses=None):
        # settings 在每次请求开始从模拟宿主重新读取，而不是修改旧快照。
        return WorkerContext(
            task_id,
            channel,
            event or Event(),
            uses or ("library.import@1", "config@1", "resource@1"),
            {"workspace": str(self.workspace), "settings": channel.settings},
            permissions={"library": ["write"]},
        )

    def image_bytes(self):
        # 生成有效本地图片，不使用外部账号、网络或文件样本。
        from PIL import Image

        output = io.BytesIO()
        Image.new("RGBA", (4, 4), (255, 0, 0, 128)).save(output, format="WEBP")
        return output.getvalue()

    def test_descriptor_registration_defaults_and_secret(self):
        descriptor = load_descriptor(ROOT)
        registrar = Registrar(descriptor["actions"], descriptor["services"])
        self.provider.register(registrar)
        registrar.freeze()
        self.assertEqual(
            descriptor["runtime"]["entry_point"]["group"], "ohmymeme.plugins.v3"
        )
        self.assertEqual(
            apply_defaults(descriptor["settings"]["schema"], {}),
            {"tdata_path": "", "convert_webm": True, "ffmpeg_path": ""},
        )
        action = next(a for a in descriptor["actions"] if a["id"] == "import")
        self.assertTrue(action["input_schema"]["properties"]["passcode"]["x-secret"])
        result = registrar.dispatch("inspect", self.context, {})
        self.assertFalse(result["valid"])
        self.assertEqual(
            descriptor["migrations"][0]["rules"][0]["source"], "tg_tdata_path"
        )
        for payload in descriptor["runtime"]["payloads"]:
            self.assertFalse((ROOT / payload["root"]).exists())

    def test_no_host_imports_or_path_tool_lookup(self):
        path = ROOT / "src/ohmymeme_plugin_telegram/__init__.py"
        tree = ast.parse(path.read_text("utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertFalse((node.module or "").startswith("ohmymeme."))
            elif isinstance(node, ast.Import):
                self.assertFalse(
                    any(a.name.startswith("ohmymeme.") for a in node.names)
                )
        self.assertFalse(tg._check_ffmpeg("ffmpeg"))
        self.assertFalse(tg._check_ffmpeg(""))

    def test_factory_state_and_elapsed_are_independent(self):
        other = tg.create_plugin()
        self.provider._t0 = time.monotonic() - 5
        self.provider._update_tg(status="converting", progress=50)
        self.assertGreaterEqual(self.provider.get_tg_progress()["elapsed_s"], 4)
        self.assertEqual(other.get_tg_progress()["status"], "idle")
        self.provider._reset_state()
        self.assertEqual(self.provider.get_tg_progress()["elapsed_s"], 0)
        self.assertIsNone(self.provider._t0)

    def test_picker_and_inspect_do_not_persist_or_read_key_bytes(self):
        self.context.paths = [str(self.root)]
        selected = self.provider.pick_path(self.context, {})
        arguments = {"tdata_path": selected["grant_id"]}
        self.assertFalse(self.provider.inspect(self.context, arguments)["valid"])
        (self.root / "key_data").write_bytes(b"fixture")
        with patch.object(tg, "read_local_key", side_effect=AssertionError):
            self.assertTrue(self.provider.inspect(self.context, arguments)["valid"])
        self.assertNotIn("tdata_path", self.context.settings)
        self.assertNotIn("config@1", [call[0] for call in self.context.calls])
        self.context.paths = []
        self.assertTrue(self.provider.pick_path(self.context, {})["cancelled"])

    def test_pick_tool_and_save_configuration(self):
        tool = self.root / "fixture-ffmpeg"
        tool.write_bytes(b"not-executed")
        self.context.paths = [str(tool)]
        self.assertEqual(self.provider.pick_tool(self.context, {})["display_path"], str(tool))
        self.assertNotIn("ffmpeg_path", self.context.settings)
        self.assertEqual(
            self.context.calls[0], ("dialog@1", "pick_path", {
                "kind": "file", "mode": "execute", "setting": "ffmpeg_path"})
        )
        self.provider.save_settings(self.context, {"convert_webm": False})
        self.assertFalse(self.context.settings["convert_webm"])

    def test_inspect_without_grant_returns_hints_without_probing(self):
        with (
            patch.object(tg.platform, "system", return_value="Linux"),
            patch.object(tg.os.path, "isdir", side_effect=AssertionError),
            patch.object(tg.os, "listdir", side_effect=AssertionError),
        ):
            result = self.provider.inspect(self.context, {})
        self.assertFalse(result["valid"])
        self.assertIn("~/.local/share/TelegramDesktop/tdata", result["candidates"])
        self.assertEqual(self.context.calls, [])

    def test_legacy_and_revoked_tdata_require_reselection(self):
        self.context.settings["tdata_path"] = "opaque-revoked"
        self.assertEqual(self.provider.inspect(self.context, {})["error_code"], "invalid_tdata")
        dict.__setitem__(self.context.settings, "tdata_path", str(self.root))
        self.assertEqual(self.provider.inspect(self.context, {})["error_code"], "invalid_tdata")

    def test_invalid_path_and_empty_detection(self):
        self.context.settings["tdata_path"] = str(self.root / "missing")
        result = self.provider.run_import(self.context, {})
        self.assertEqual(result["error_code"], "invalid_tdata")
        self.context.settings.clear()
        with patch.object(tg, "tdata_candidates", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "migration_required"):
                self.provider.run_import(self.context, {})

    def test_bad_key_does_not_emit_transient_password(self):
        self.fixture_tdata()
        secret = "fixture-only-secret"
        with (
            patch.object(tg, "read_local_key", side_effect=ValueError(secret)),
            self.assertLogs(tg.logger) as logs,
        ):
            result = self.provider.run_import(self.context, {"passcode": secret})
        self.assertEqual(result["error_code"], "bad_key")
        emissions = repr(self.context.events) + repr(result) + repr(logs.output)
        self.assertNotIn(secret, emissions)
        self.assertNotIn("passcode", self.context.settings)
        self.assertIsNone(self.provider._context)

    def test_no_cache(self):
        source = self.root / "tdata"
        source.mkdir()
        (source / "key_datas").write_bytes(b"fixture")
        self.context.settings["tdata_path"] = str(source)
        with patch.object(tg, "read_local_key", return_value=b"k" * 256):
            result = self.provider.run_import(self.context, {})
        self.assertEqual(result["error_code"], "no_cache")

    def test_import_calls_real_public_shape_with_relative_paths(self):
        self.fixture_tdata()
        self.context.settings["ffmpeg_path"] = "revoked-unused-tool"
        from PIL import Image

        data = io.BytesIO()
        Image.new("RGBA", (4, 4), "red").save(data, format="WEBP")
        paths = []
        self.context.on_import = lambda items: paths.extend(items)
        descriptor = load_descriptor(ROOT)
        registrar = Registrar(descriptor["actions"], descriptor["services"])
        self.provider.register(registrar)
        registrar.freeze()
        with (
            patch.object(tg, "read_local_key", return_value=b"k" * 256),
            patch.object(tg, "decrypt_tdf_file", return_value=data.getvalue()),
        ):
            result = registrar.dispatch(
                "import", self.context, {"passcode": "ephemeral"}
            )
        self.assertEqual(result["status"], "done")
        self.assertNotIn("execute", [args.get("mode") for _, _, args in self.context.calls])
        self.assertEqual(result["imported"], 1)
        self.assertEqual(
            paths, [{"path": "telegram/tg_0.webp", "original_name": "tg_0"}]
        )
        self.assertEqual(
            (self.workspace / paths[0]["path"]).read_bytes(), data.getvalue()
        )
        self.assertEqual(
            self.context.calls[-1][0:2], ("library.import@1", "import_batch")
        )

    def test_missing_ffmpeg_is_explicit_and_does_not_spawn(self):
        self.fixture_tdata(webm=True)
        with (
            patch.object(tg, "read_local_key", return_value=b"k" * 256),
            patch.object(
                tg, "decrypt_tdf_file", return_value=b"\x1a\x45\xdf\xa3fixture"
            ),
            patch.object(tg.subprocess, "Popen") as popen,
        ):
            result = self.provider.run_import(self.context, {})
        self.assertEqual(result["error_code"], "no_ffmpeg")
        popen.assert_not_called()

    def test_linked_key_marker_is_not_used(self):
        self.fixture_tdata()
        with (
            patch.object(tg, "_is_link", side_effect=lambda path: Path(path).name.startswith("key_data")),
            patch.object(tg, "read_local_key", side_effect=AssertionError),
        ):
            self.assertFalse(self.provider.inspect(self.context, {})["valid"])
            self.assertEqual(self.provider.run_import(self.context, {})["error_code"], "invalid_tdata")

    def test_cancel_before_and_during_decrypt_never_imports(self):
        self.context = FakeContext(self.workspace, cancelled=lambda: True)
        with self.assertRaises(TaskCancelled):
            self.provider.run_import(self.context, {})
        self.context = FakeContext(self.workspace)
        self.fixture_tdata()
        cancelled = [False]
        self.context._cancelled = lambda: cancelled[0]

        def decrypt(path, key):
            # 模拟解密期间到达取消请求。
            cancelled[0] = True
            return b"\x1a\x45\xdf\xa3fixture"

        with (
            patch.object(tg, "read_local_key", return_value=b"k" * 256),
            patch.object(tg, "decrypt_tdf_file", side_effect=decrypt),
        ):
            with self.assertRaises(TaskCancelled):
                self.provider.run_import(self.context, {})
        self.assertEqual(self.provider.get_tg_progress()["status"], "cancelled")
        self.assertFalse(any(call[0] == "library.import@1" for call in self.context.calls))

    def test_convert_uses_explicit_tool_and_alpha_quality_options(self):
        tool = self.root / "ffmpeg"
        tool.write_bytes(b"fixture")
        self.provider._ffmpeg_path = str(tool)
        proc = DummyProc()
        with patch.object(tg.subprocess, "Popen", return_value=proc) as popen:
            self.assertTrue(
                self.provider.convert_webm_to_webp("fixture.webm", "fixture.webp")
            )
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[0], str(tool))
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "libvpx-vp9")
        self.assertEqual(cmd[cmd.index("-quality") + 1], "80")
        self.assertEqual(cmd[cmd.index("-lossless") + 1], "0")
        self.assertLess(cmd.index("-c:v"), cmd.index("-i"))
        self.assertFalse(self.provider._processes)

    def test_timeout_and_cancel_reap_process(self):
        tool = self.root / "ffmpeg"
        tool.write_bytes(b"fixture")
        self.provider._ffmpeg_path = str(tool)
        proc = DummyProc(raised=subprocess.TimeoutExpired("ffmpeg", 1))
        with patch.object(tg.subprocess, "Popen", return_value=proc):
            self.assertFalse(self.provider.convert_webm_to_webp("in", "out", timeout=0))
        self.assertTrue(proc.killed and proc.waited)
        proc = DummyProc()
        self.provider._context = FakeContext(self.workspace, cancelled=lambda: True)
        with patch.object(tg.subprocess, "Popen", return_value=proc):
            with self.assertRaises(TaskCancelled):
                self.provider.convert_webm_to_webp("in", "out")
        self.assertTrue(proc.killed and proc.waited)
        self.assertFalse(self.provider._processes)

    def test_detect_extension_and_content_limits(self):
        for data, ext in [
            (b"\xff\xd8\xffx", ".jpg"),
            (b"\x89PNG", ".png"),
            (b"GIF89a", ".gif"),
            (b"RIFFxxxxWEBP", ".webp"),
            (b"\x1a\x45\xdf\xa3", ".webm"),
            (b"RIFFxxxxOTHER", ""),
            (b"RIFFxxxxWEBPX", ".webp"),
            (b"ZZZZQQQQ", ""),
        ]:
            self.assertEqual(tg.detect_extension(data), ext)
        with self.assertRaises(ValueError):
            tg._validate_media(b"x" * (20 * 1024 * 1024 + 1), ".webm")
        with self.assertRaises(Exception):
            tg._validate_media(b"RIFFxxxxWEBPbroken", ".webp")

    def test_key_derivation_and_tdf_integrity(self):
        salt = b"salt"
        for password, iterations in [(b"", 1), (b"secret", 100000)]:
            with patch.object(tg.hashlib, "pbkdf2_hmac", return_value=b"key") as derive:
                self.assertEqual(
                    tg._create_local_key(password, salt), bytearray(b"key")
                )
            self.assertEqual(
                derive.call_args.args,
                (
                    "sha512",
                    hashlib.sha512(salt + password + salt).digest(),
                    salt,
                    iterations,
                    256,
                ),
            )
        payload, version = b"fixture-payload", bytes(4)
        digest = hashlib.md5(
            payload + len(payload).to_bytes(4, "little") + version + b"TDF$"
        ).digest()
        path = self.root / "key_datas"
        path.write_bytes(b"TDF$" + version + payload + digest)
        self.assertEqual(tg._read_tdf_file(path), payload)
        path.write_bytes(path.read_bytes()[:-1] + b"!")
        with self.assertRaises(ValueError):
            tg._read_tdf_file(path)

    def test_read_key_ige_and_tdef_ctr_wiring(self):
        chunks = [b"salt", b"encrypted", b"info"]
        serialized = b"".join(struct.pack(">I", len(c)) + c for c in chunks)
        with (
            patch.object(tg, "_read_tdf_file", return_value=serialized),
            patch.object(tg, "_create_local_key", return_value=b"derived") as derive,
            patch.object(tg, "_decrypt_local", return_value=b"local") as decrypt,
        ):
            self.assertEqual(tg.read_local_key("fixture", "password"), b"local")
            derive.assert_called_once_with(b"password", b"salt")
            decrypt.assert_called_once_with(b"encrypted", b"derived")
        crypto = Mock()
        crypto.ige256_decrypt.return_value = bytes(16)
        with patch.object(tg, "_import_tgcrypto", return_value=crypto):
            self.assertEqual(
                tg._aes_decrypt_local(bytes(16), bytes(256), bytes(16)), bytes(16)
            )
        key, salt, head = bytes(256), bytes(64), bytes(16)
        path = self.root / "cache"
        path.write_bytes(b"TDEF" + salt + bytes(48) + b"encrypted")
        decryptor = Mock()
        decryptor.decrypt.side_effect = [
            head + hashlib.sha256(key + salt + head).digest(),
            b"plain",
        ]
        with patch.object(tg, "_CTRDecryptor", return_value=decryptor):
            self.assertEqual(tg.decrypt_tdef_file(path, key), b"plain")
        with patch.object(tg, "_import_crypto", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "cryptography"):
                tg._CTRDecryptor(bytes(32), bytes(16)).decrypt(bytes(16))

    def test_dedup_preserves_animation_and_different_static(self):
        from PIL import Image

        animated, same, other = [
            self.root / name for name in ("animated.webp", "same.webp", "other.webp")
        ]
        first = Image.new("RGB", (32, 32), (200, 30, 30))
        first.save(
            animated,
            format="WEBP",
            save_all=True,
            append_images=[Image.new("RGB", (32, 32), (180, 30, 30))],
            duration=100,
        )
        first.save(same, format="WEBP")
        Image.new("RGB", (32, 32), (20, 200, 40)).save(other, format="WEBP")
        kept, skipped = tg.dedup_static_against_animated(
            [str(animated), str(same), str(other)], threshold=0.05
        )
        self.assertEqual(skipped, 1)
        self.assertEqual(set(kept), {str(animated), str(other)})
        self.assertEqual(
            tg.dedup_static_against_animated([str(same), str(other)]),
            ([str(same), str(other)], 0),
        )

    def test_worker_context_progress_and_callback_envelopes(self):
        self.fixture_tdata()
        channel = FixtureChannel(self.context.settings)
        context = self.worker_context(channel, task_id="frame-task")
        data = self.image_bytes()
        with (
            patch.object(tg, "read_local_key", return_value=bytes(256)),
            patch.object(tg, "decrypt_tdf_file", return_value=data),
        ):
            result = self.registrar().dispatch("import", context, {})
        self.assertEqual(result["imported"], 1)
        self.assertTrue(channel.notifications)
        for method, params in channel.notifications:
            self.assertEqual(method, "progress")
            self.assertEqual(set(params), {"task_id", "value"})
            self.assertEqual(params["task_id"], "frame-task")
            self.assertIsInstance(params["value"]["message"], str)
            self.assertIsInstance(params["value"]["progress"], int)
        self.assertEqual(channel.notifications[-1][1]["value"], result)
        method, params = channel.calls[-1]
        self.assertEqual(method, "callback.call")
        self.assertEqual(params["task_id"], "frame-task")
        self.assertEqual(params["service"], "library.import@1")
        self.assertEqual(params["method"], "import_batch")
        self.assertEqual((self.workspace / channel.items[0]["path"]).read_bytes(), data)

    def test_missing_crypto_dependencies_follow_production_import_path(self):
        source = self.fixture_tdata()
        registrar = self.registrar()
        serialized = b"".join(
            struct.pack(">I", len(c)) + c for c in (b"salt", b"ciphertext", b"info")
        )
        with (
            patch.object(tg, "_read_tdf_file", return_value=serialized),
            patch.object(tg, "_create_local_key", return_value=bytes(256)),
            patch.object(tg, "_import_tgcrypto", return_value=None),
            patch.object(tg.subprocess, "Popen") as popen,
        ):
            result = registrar.dispatch("import", self.context, {"passcode": "once"})
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "no_tgcrypto")
        popen.assert_not_called()
        (source / "user_data/cache/fake").write_bytes(b"TDEF" + bytes(112))
        with (
            patch.object(tg, "read_local_key", return_value=bytes(256)),
            patch.object(tg, "_import_crypto", return_value=None),
        ):
            result = registrar.dispatch("import", self.context, {})
        self.assertEqual(result["error_code"], "no_cryptography")
        self.assertFalse(any(call[0] == "library.import@1" for call in self.context.calls))

    def test_parallel_conversion_main_path_counts_failures_and_drains(self):
        source = self.fixture_tdata(webm=True)
        for number in range(4):
            (source / f"user_data/cache/fake-{number}").write_bytes(b"TDF$fixture")
        tool = self.root / "explicit-ffmpeg"
        tool.write_bytes(b"never-executed")
        self.context.settings["ffmpeg_path"] = str(tool)
        channel = FixtureChannel(self.context.settings)
        context = self.worker_context(channel)
        processes = []
        data = self.image_bytes()

        def spawn(command, **kwargs):
            # 真正走转换函数与线程池，只有进程边界被替换。
            self.assertEqual(command[0], str(tool))
            path = Path(command[-1])
            failed = path.stem == "tg_0"
            if not failed:
                path.write_bytes(data)
            proc = DummyProc(ret=1 if failed else 0)
            processes.append(proc)
            return proc

        with (
            patch.object(tg, "read_local_key", return_value=bytes(256)),
            patch.object(tg, "decrypt_tdf_file", return_value=b"\x1a\x45\xdf\xa3fake"),
            patch.object(tg.subprocess, "Popen", side_effect=spawn),
        ):
            result = self.registrar().dispatch("import", context, {})
        self.assertEqual(type(self.provider._lock).__name__, "RLock")
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["convert_failed"], 1)
        self.assertEqual(result["imported"], 4)
        self.assertEqual(len(processes), 5)
        self.assertTrue(all(proc.returncode is not None for proc in processes))
        self.assertFalse(self.provider._processes)
        converted = [
            p[1]["value"]
            for p in channel.notifications
            if p[1]["value"]["status"] == "converting"
        ]
        self.assertEqual(max(p["done"] for p in converted), 5)
        self.assertTrue(all(p["done"] <= p["total"] for p in converted))
        self.assertEqual(len(channel.items), 4)

    def test_task_cancellation_drains_before_final_progress(self):
        self.fixture_tdata(webm=True)
        tool = self.root / "explicit-ffmpeg"
        tool.write_bytes(b"never-executed")
        self.context.settings["ffmpeg_path"] = str(tool)
        channel = FixtureChannel(self.context.settings)
        event = Event()
        context = self.worker_context(channel, event=event)
        proc = DummyProc()

        def spawn(*args, **kwargs):
            # 模拟工具启动后取消；取消进度必须晚于 kill/wait。
            event.set()
            return proc

        def notify(method, params):
            if params["value"]["status"] == "cancelled":
                self.assertTrue(proc.killed and proc.waited)
                self.assertIsNotNone(proc.returncode)

        channel.on_notify = notify
        with (
            patch.object(tg, "read_local_key", return_value=bytes(256)),
            patch.object(tg, "decrypt_tdf_file", return_value=b"\x1a\x45\xdf\xa3fake"),
            patch.object(tg.subprocess, "Popen", side_effect=spawn),
        ):
            with self.assertRaises(TaskCancelled):
                self.registrar().dispatch("import", context, {})
        self.assertFalse(channel.items)
        self.assertFalse(self.provider._processes)
        self.assertIsNone(self.provider._context)
        self.assertEqual(channel.notifications[-1][1]["value"]["status"], "cancelled")

    def test_undrained_process_never_reports_success(self):
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = subprocess.TimeoutExpired("fixture", 5)
        self.provider._processes.add(proc)
        with self.assertRaises(tg.TelegramError) as raised:
            self.provider._reap_proc(proc)
        self.assertEqual(raised.exception.code, "process_not_drained")
        self.assertIn(proc, self.provider._processes)
        self.assertEqual(proc.kill.call_count, 2)
        self.assertEqual(proc.wait.call_count, 2)
        self.assertEqual(self.provider.get_tg_progress()["status"], "error")

    def test_next_task_cannot_start_before_residual_process_drains(self):
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = subprocess.TimeoutExpired("fixture", 5)
        self.provider._processes.add(proc)
        with patch.object(tg, "read_local_key") as read_key:
            with self.assertRaises(tg.TelegramError) as raised:
                self.registrar().dispatch("import", self.context, {})
        self.assertEqual(raised.exception.code, "process_not_drained")
        self.assertIsNone(self.provider._context)
        self.assertEqual(self.context.events[-1]["error_code"], "process_not_drained")
        read_key.assert_not_called()

    def test_multiple_settings_requests_use_fresh_host_snapshots(self):
        self.fixture_tdata(webm=True)
        channel = FixtureChannel(self.context.settings)
        registrar = self.registrar()
        old = self.worker_context(channel)
        registrar.dispatch("save-settings", old, {"convert_webm": False})
        registrar.dispatch(
            "save-settings", self.worker_context(channel), {"convert_webm": True}
        )
        self.assertTrue(old.settings["convert_webm"])
        data = self.image_bytes()
        with (
            patch.object(tg, "read_local_key", return_value=bytes(256)),
            patch.object(tg, "decrypt_tdf_file", return_value=b"\x1a\x45\xdf\xa3fake"),
        ):
            first = registrar.dispatch("import", self.worker_context(channel), {})
        self.assertEqual(first["error_code"], "no_ffmpeg")
        registrar.dispatch(
            "save-settings", self.worker_context(channel), {"convert_webm": False}
        )
        with (
            patch.object(tg, "read_local_key", return_value=bytes(256)),
            patch.object(tg, "decrypt_tdf_file", return_value=data),
        ):
            second = registrar.dispatch(
                "import", self.worker_context(channel, task_id="task-two"), {}
            )
        self.assertEqual(second["imported"], 1)
        self.assertEqual(channel.calls[-1][1]["task_id"], "task-two")
        self.assertIsNone(self.provider._context)
        self.assertEqual(self.provider._ffmpeg_path, "")

    def test_cancelled_task_does_not_poison_next_context(self):
        self.fixture_tdata()
        channel = FixtureChannel(self.context.settings)
        event = Event()
        event.set()
        with self.assertRaises(TaskCancelled):
            self.registrar().dispatch(
                "import", self.worker_context(channel, event=event), {}
            )
        with (
            patch.object(tg, "read_local_key", return_value=bytes(256)),
            patch.object(tg, "decrypt_tdf_file", return_value=self.image_bytes()),
        ):
            result = self.registrar().dispatch(
                "import", self.worker_context(channel, task_id="fresh-task"), {}
            )
        self.assertEqual(result["status"], "done")
        self.assertEqual(channel.calls[-1][1]["task_id"], "fresh-task")

    def test_cancel_after_first_library_batch_keeps_committed_count(self):
        source = self.fixture_tdata()
        for number in range(20):
            (source / f"user_data/cache/fake-{number}").write_bytes(b"TDF$fixture")
        channel = FixtureChannel(self.context.settings)
        event = Event()
        channel.on_import = lambda items: event.set()
        with (
            patch.object(tg, "read_local_key", return_value=bytes(256)),
            patch.object(tg, "decrypt_tdf_file", return_value=self.image_bytes()),
        ):
            with self.assertRaises(TaskCancelled):
                self.registrar().dispatch(
                    "import", self.worker_context(channel, event=event), {}
                )
        self.assertEqual(sum(call[1]["service"] == "library.import@1" for call in channel.calls), 1)
        self.assertEqual(len(channel.items), 20)
        final = channel.notifications[-1][1]["value"]
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(final["imported"], 20)
        self.assertFalse(
            any(p[1]["value"]["status"] == "done" for p in channel.notifications)
        )

    def test_error_results_have_codes_and_enforce_declared_schema(self):
        self.context.settings["tdata_path"] = str(self.root / "invalid")
        registrar = self.registrar()
        result = registrar.dispatch("import", self.context, {})
        self.assertEqual(result["error_code"], "invalid_tdata")
        schema = next(
            a for a in load_descriptor(ROOT)["actions"] if a["id"] == "import"
        )["result_schema"]
        for key, value in [
            ("error_code", "unknown"),
            ("progress", 101),
            ("imported", -1),
            ("status", "idle"),
        ]:
            invalid = {**result, key: value}
            with self.subTest(key=key), self.assertRaises(ValidationError):
                validate_value(invalid, schema)
        invalid = dict(result)
        del invalid["error_code"]
        with self.assertRaises(ValidationError):
            validate_value(invalid, schema)
        with self.assertRaises(ValidationError):
            registrar.dispatch("import", self.context, {"passcode": ["invalid"]})

    def test_malformed_library_result_gets_plugin_error_code(self):
        self.fixture_tdata()
        channel = FixtureChannel(self.context.settings)
        channel.import_result = {"imported_ids": "invalid", "rejected": 0}
        with (
            patch.object(tg, "read_local_key", return_value=bytes(256)),
            patch.object(tg, "decrypt_tdf_file", return_value=self.image_bytes()),
        ):
            result = self.registrar().dispatch(
                "import", self.worker_context(channel), {}
            )
        self.assertEqual(result["error_code"], "invalid_import_result")
        self.assertEqual(result["status"], "error")

    def test_unexpected_library_error_is_coded_without_password_echo(self):
        self.fixture_tdata()
        secret = "ephemeral-password"
        channel = FixtureChannel(self.context.settings)
        channel.on_import = Mock(side_effect=RuntimeError(secret))
        with (
            patch.object(tg, "read_local_key", return_value=bytes(256)),
            patch.object(tg, "decrypt_tdf_file", return_value=self.image_bytes()),
        ):
            result = self.registrar().dispatch(
                "import", self.worker_context(channel), {"passcode": secret}
            )
        self.assertEqual(result["error_code"], "import_failed")
        self.assertNotIn(secret, repr(result) + repr(channel.notifications))

    def test_local_decryption_checksum_and_tdf_payload_are_preserved(self):
        payload = b"fixture-plain"
        decrypted = struct.pack("<I", len(payload) + 4) + payload
        checksum = hashlib.sha1(decrypted).digest()[:16]
        with patch.object(tg, "_aes_decrypt_local", return_value=decrypted):
            self.assertEqual(
                tg._decrypt_local(checksum + b"cipher", bytes(256)), payload
            )
            with self.assertRaises(ValueError):
                tg._decrypt_local(bytes(16) + b"cipher", bytes(256))
        encrypted = b"encrypted-payload"
        with (
            patch.object(
                tg,
                "_read_tdf_file",
                return_value=struct.pack(">I", len(encrypted)) + encrypted,
            ),
            patch.object(tg, "_decrypt_local", return_value=payload) as decrypt,
        ):
            self.assertEqual(tg.decrypt_tdf_file("fixture", bytes(256)), payload)
        decrypt.assert_called_once_with(encrypted, bytes(256))

    def test_ui_uses_sdk2_and_not_legacy_bridges(self):
        script = (ROOT / "src/ohmymeme_plugin_telegram/ui/index.js").read_text("utf-8")
        self.assertIn("type: 'ready', sdk: 3", script)
        self.assertIn("request('task.get'", script)
        self.assertIn("request('task.cancel'", script)
        for old in (
            "pywebview",
            "start_tg_import",
            "get_tg_import_progress",
            "localStorage",
            "fetch(",
        ):
            self.assertNotIn(old, script)


if __name__ == "__main__":
    unittest.main()
