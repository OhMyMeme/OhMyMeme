import ast
import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(REPO / "packages/plugin-sdk/src"))

import ohmymeme_plugin_telegram as telegram  # noqa: E402
import runtime_fixture as fixture  # noqa: E402


class TestRuntimeFixture(unittest.TestCase):
    def setUp(self):
        # 仅使用本测试创建的临时目录，不发现或读取账号路径。
        preferred = Path(tempfile.gettempdir()) / "opencode"
        self.temporary = tempfile.TemporaryDirectory(
            prefix="telegram-fixture-unit-",
            dir=preferred if preferred.is_dir() else None,
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_independent_tdf_oracle_matches_real_production_decryption(self):
        # 生成时生产 helper 全部禁用，解密验证在生成之后单独执行。
        with (
            patch.object(telegram, "read_local_key", side_effect=AssertionError),
            patch.object(telegram, "decrypt_tdf_file", side_effect=AssertionError),
            patch.object(telegram, "_prepare_aes_oldmtp", side_effect=AssertionError),
        ):
            result = fixture.make_tdata(self.root / "tdf")
        self.assertEqual(set(result), {"path", "expected_image_bytes", "expectedhash"})
        source = Path(result["path"])
        key = telegram.read_local_key(str(source / "key_datas"), "fixture-only")
        self.assertEqual(key, bytes(range(256)))
        actual = telegram.decrypt_tdf_file(str(source / "user_data/cache/item"), key)
        self.assertEqual(actual, result["expected_image_bytes"])
        self.assertEqual(hashlib.sha256(actual).hexdigest(), result["expectedhash"])
        from PIL import Image

        with Image.open(io.BytesIO(actual)) as image:
            self.assertEqual(image.size, (2, 2))
            self.assertEqual(
                image.convert("RGBA").tobytes(),
                bytes(value for pixel in fixture._PIXELS for value in pixel),
            )
            self.assertEqual(getattr(image, "n_frames", 1), 1)

    def test_empty_and_utf8_passwords_use_real_derivation(self):
        for number, password in enumerate(("", "夹具-only")):
            with self.subTest(password=password):
                result = fixture.make_tdata(self.root / str(number), password)
                key = telegram.read_local_key(
                    str(Path(result["path"]) / "key_datas"), password
                )
                self.assertEqual(key, bytes(range(256)))

    def test_wrong_password_is_rejected_by_real_key_reader(self):
        result = fixture.make_tdata(self.root / "password")
        with self.assertRaises(ValueError):
            telegram.read_local_key(
                str(Path(result["path"]) / "key_datas"), "incorrect-fixture-password"
            )

    def test_tdef_second_image_matches_real_cryptography_path(self):
        # TDEF 独立编码包含 48 字节头，验证生产解密跨头部的 CTR 计数。
        first = fixture.make_tdata(self.root / "ctr")
        second = fixture.add_tdef_cache(first["path"])
        key = telegram.read_local_key(
            str(Path(first["path"]) / "key_datas"), "fixture-only"
        )
        actual = telegram.decrypt_tdef_file(second["path"], key)
        self.assertEqual(actual, second["expected_image_bytes"])
        self.assertEqual(hashlib.sha256(actual).hexdigest(), second["expectedhash"])
        self.assertNotEqual(actual, first["expected_image_bytes"])
        from PIL import Image

        with Image.open(io.BytesIO(actual)) as image:
            self.assertEqual(image.size, (2, 2))
            self.assertEqual(
                image.convert("RGBA").tobytes(),
                bytes(value for pixel in fixture._CTR_PIXELS for value in pixel),
            )

    def test_fixed_inputs_are_reproducible_without_account_data(self):
        first = fixture.make_tdata(self.root / "first")
        second = fixture.make_tdata(self.root / "second")
        self.assertEqual(first["expected_image_bytes"], second["expected_image_bytes"])
        self.assertEqual(first["expectedhash"], second["expectedhash"])
        for name in ("key_datas", "user_data/cache/item"):
            self.assertEqual(
                (Path(first["path"]) / name).read_bytes(),
                (Path(second["path"]) / name).read_bytes(),
            )
        tree = ast.parse(Path(fixture.__file__).read_text("utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertFalse((node.module or "").startswith("ohmymeme"))
            elif isinstance(node, ast.Import):
                self.assertFalse(any(a.name.startswith("ohmymeme") for a in node.names))

    def test_existing_data_is_not_overwritten_or_recursively_removed(self):
        path = self.root / "occupied"
        path.mkdir()
        sentinel = path / "sentinel"
        sentinel.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "fixture_root_must_be_empty"):
            fixture.make_tdata(path)
        self.assertEqual(sentinel.read_bytes(), b"keep")
        with self.assertRaisesRegex(ValueError, "not_generated_runtime_fixture"):
            fixture.add_tdef_cache(path)
        self.assertEqual(list(path.iterdir()), [sentinel])
        result = fixture.make_tdata(self.root / "generated")
        second = fixture.add_tdef_cache(result["path"])
        original = Path(second["path"]).read_bytes()
        with self.assertRaises(FileExistsError):
            fixture.add_tdef_cache(result["path"])
        self.assertEqual(Path(second["path"]).read_bytes(), original)

    def test_corrupt_tdf_checksum_and_tdef_header_are_rejected(self):
        first = fixture.make_tdata(self.root / "corrupt")
        source = Path(first["path"])
        key = telegram.read_local_key(str(source / "key_datas"), "fixture-only")
        cache = source / "user_data/cache/item"
        corrupt = bytearray(cache.read_bytes())
        corrupt[-1] ^= 1
        cache.write_bytes(corrupt)
        with self.assertRaisesRegex(ValueError, "MD5 checksum"):
            telegram.decrypt_tdf_file(str(cache), key)
        second = fixture.add_tdef_cache(source)
        cache = Path(second["path"])
        corrupt = bytearray(cache.read_bytes())
        corrupt[4 + 64] ^= 1
        cache.write_bytes(corrupt)
        with self.assertRaisesRegex(ValueError, "wrong key"):
            telegram.decrypt_tdef_file(str(cache), key)


if __name__ == "__main__":
    unittest.main()
