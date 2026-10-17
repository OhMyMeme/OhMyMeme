import io
import sys
from importlib import metadata
from pathlib import Path

LOCAL_INVENTORY_GLOBS = (
    "tgcrypto*.pyd", "tgcrypto*.so", "tgcrypto-*.dist-info",
    "cryptography", "cryptography-*.dist-info", "cryptography.libs",
    "cffi", "cffi-*.dist-info", "_cffi_backend*.pyd", "_cffi_backend*.so",
    "pycparser", "pycparser-*.dist-info", "PIL", "pillow-*.dist-info", "pillow.libs",
)
IGE_CIPHER = "dc95c078a2408989ad48a21492842087"
CTR_KEY = "2b7e151628aed2a6abf7158809cf4f3c"
CTR_IV = "f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff"
CTR_PLAIN = "6bc1bee22e409f96e93d7e117393172a"
CTR_CIPHER = "874d6191b620e3261bef6864990db6ce"


# 向量或编解码不一致必须失败，不受 Python -O 的 assert 开关影响。
def _equal(actual, expected, label):
    if actual != expected:
        raise RuntimeError(label + " mismatch")


# 记录实际 distribution 版本及 METADATA 来源，不依赖宿主版本表。
def _distributions(names, distribution=metadata.distribution):
    result = {}
    for name in names:
        installed = distribution(name)
        entry = next((item for item in installed.files or ()
                      if item.name == "METADATA" and item.parent.name.endswith(".dist-info")), None)
        if entry is None:
            raise RuntimeError("distribution METADATA missing: " + name)
        result[name] = {
            "version": installed.version,
            "metadata": str(Path(installed.locate_file(entry)).resolve()),
        }
    return result


# 在内存中实际编码再解码 RGBA 图片，避免只证明模块能 import。
def _roundtrip(image_module, source, image_format):
    buffer = io.BytesIO()
    options = {"lossless": True, "exact": True} if image_format == "WEBP" else {}
    source.save(buffer, format=image_format, **options)
    encoded = buffer.getvalue()
    with image_module.open(io.BytesIO(encoded)) as decoded:
        decoded.load()
        _equal(decoded.size, source.size, image_format + " size")
        with decoded.convert("RGBA") as rgba:
            _equal(rgba.tobytes(), source.tobytes(), image_format + " pixels")
    return {"encoded_bytes": len(encoded), "pixels_equal": True}


# 仅证明本地原生原语，不读取账号，不执行 Telegram 生产解密链。
def run(context, arguments):
    if type(arguments) is not dict or arguments:
        raise ValueError("probe accepts only an empty object")
    context.check_cancelled()
    import tgcrypto
    import cryptography
    import cffi
    import _cffi_backend
    import pycparser
    from cryptography.hazmat.bindings import _rust
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from PIL import Image, _imaging, _webp
    import PIL

    context.report({"phase": "native-primitives", "message": "校验固定向量和图片编解码"})
    zero = bytes(16)
    cipher = bytes.fromhex(IGE_CIPHER)
    _equal(tgcrypto.ige256_decrypt(cipher, bytes(32), bytes(32)), zero, "AES256 IGE decrypt")
    _equal(tgcrypto.ige256_encrypt(zero, bytes(32), bytes(32)), cipher, "AES256 IGE encrypt")
    aes = Cipher(algorithms.AES(bytes.fromhex(CTR_KEY)), modes.CTR(bytes.fromhex(CTR_IV)))
    encryptor = aes.encryptor()
    encrypted = encryptor.update(bytes.fromhex(CTR_PLAIN)) + encryptor.finalize()
    _equal(encrypted, bytes.fromhex(CTR_CIPHER), "AES128 CTR encrypt")
    decryptor = aes.decryptor()
    _equal(decryptor.update(encrypted) + decryptor.finalize(), bytes.fromhex(CTR_PLAIN), "AES128 CTR decrypt")
    with Image.new("RGBA", (2, 2)) as source:
        source.putdata([(255, 0, 0, 255), (0, 255, 0, 128),
                        (0, 0, 255, 255), (0, 0, 0, 0)])
        png = _roundtrip(Image, source, "PNG")
        webp = _roundtrip(Image, source, "WEBP")
    context.check_cancelled()
    modules = {
        "tgcrypto": tgcrypto, "cryptography": cryptography,
        "cryptography.hazmat.bindings._rust": _rust,
        "cffi": cffi, "_cffi_backend": _cffi_backend, "pycparser": pycparser,
        "PIL": PIL, "PIL._imaging": _imaging, "PIL._webp": _webp,
    }
    return {
        "ok": True, "scope": "native-primitives-only",
        "production_telegram_path_verified": False, "release_payload_verified": False,
        "checks": {"aes256_ige_vector": True, "aes128_ctr_nist_vector": True,
                   "png": png, "lossless_webp": webp},
        "modules": {name: str(Path(module.__file__).resolve())
                    for name, module in modules.items()},
        "distributions": _distributions(("tgcrypto", "cryptography", "cffi", "pycparser", "Pillow")),
        "environment": {"sys_path": list(sys.path), "site_loaded": "site" in sys.modules,
                        "isolated": bool(sys.flags.isolated), "no_site": bool(sys.flags.no_site),
                        "executable": sys.executable, "prefix": sys.prefix, "base_prefix": sys.base_prefix},
    }


class Probe:
    # 测试插件只注册一个已声明动作，不继承宿主实现。
    def register(self, registrar):
        registrar.action("probe", run)


# 用本文件作为独立 payload 入口，每次创建新实例。
def create_plugin():
    return Probe()


# 只验证惰性导入、注册、空参数拒绝，不执行任何第三方原语。
def test_unit_probe_contract():
    import ast
    from unittest.mock import Mock

    module = ast.parse(Path(__file__).read_text("utf-8"))
    allowed = {"io", "sys", "importlib", "pathlib"}
    for node in module.body:
        if isinstance(node, ast.Import):
            assert all(item.name.split(".")[0] in allowed for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module.split(".")[0] in allowed
    registrar = Mock()
    first = create_plugin()
    assert first is not create_plugin()
    first.register(registrar)
    registrar.action.assert_called_once_with("probe", run)
    try:
        run(Mock(), {"unexpected": True})
    except ValueError:
        pass
    else:
        raise AssertionError("non-empty arguments accepted")


# 只校验已知常量和 helper 错误路径，不装载本机原生模块。
def test_unit_vectors_and_metadata():
    from pathlib import PurePosixPath
    from types import SimpleNamespace

    assert len(bytes.fromhex(IGE_CIPHER)) == 16
    assert all(len(bytes.fromhex(value)) == 16
               for value in (CTR_KEY, CTR_IV, CTR_PLAIN, CTR_CIPHER))
    entry = PurePosixPath("mock-1.dist-info/METADATA")
    fake = SimpleNamespace(files=[entry], version="1", locate_file=lambda path: path)
    report = _distributions(["mock"], distribution=lambda name: fake)
    assert report["mock"]["version"] == "1"
    assert report["mock"]["metadata"].endswith("METADATA")
    try:
        _equal(b"wrong", b"expected", "unit")
    except RuntimeError as error:
        assert str(error) == "unit mismatch"
    else:
        raise AssertionError("mismatch accepted")
