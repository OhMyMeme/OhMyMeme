import hashlib
import io
import logging
import lzma
import struct
from collections.abc import Callable
from pathlib import Path

from PIL import Image

from ohmymeme.adapters.media.gif_stego import decode_bytes
from ohmymeme.domain.import_policy import (
    MAX_IMAGE_BYTES,
    check_dimensions,
    extension_for_magic,
    is_stego_gif,
    validate_admission,
)
from ohmymeme.domain.imports import ValidatedImage

logger = logging.getLogger(__name__)


def _animation_frames(image):
    # APNG 的默认预览图不参与动画播放。
    if image.format not in ("GIF", "PNG", "WEBP"):
        return False
    try:
        image.seek(2 if image.info.get("default_image") else 1)
    except EOFError:
        return False
    image.load()
    return True


def _try_animation_frames(image):
    # 损坏的后续帧保持未知，首帧的既有导入准入规则照常执行。
    try:
        return _animation_frames(image)
    except (OSError, SyntaxError, ValueError, IndexError, Image.DecompressionBombError):
        return None


def inspect_animation(path):
    # 补齐时限制实际文件开销，且缺失或无法读取的文件继续保持未知。
    try:
        if path.stat().st_size > MAX_IMAGE_BYTES:
            return None
        with Image.open(path) as image:
            if not check_dimensions(*image.size)[0]:
                return None
            image.load()
            return _try_animation_frames(image)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None


def decode_desktop_stego(data: bytes) -> bytes | None:
    # 桌面入口延续对检测与解码异常的容错。
    try:
        if not is_stego_gif(data):
            return None
        restored, _extension = decode_bytes(data)
        return restored
    except Exception as error:
        logger.warning("stego decode: %s", error)
        return None


def decode_stego(data: bytes) -> bytes | None:
    # 坏隐写载荷不能作为普通 GIF 导入。
    try:
        restored, _extension = decode_bytes(data)
    except (IndexError, OSError, ValueError, lzma.LZMAError, struct.error):
        return None
    return restored


class ImportDecoder:
    def __init__(self, stego_decoder: Callable[[bytes], bytes | None] = decode_stego):
        self._stego_decoder = stego_decoder

    def is_oversized(self, data):
        # 仅识别可以读取图片头的超限文件，普通解码失败不作超限处理。
        if not extension_for_magic(data):
            return False
        try:
            with Image.open(io.BytesIO(data)) as image:
                return (
                    len(data) > MAX_IMAGE_BYTES
                    or check_dimensions(*image.size)[1] == "too_large"
                )
        except Image.DecompressionBombError:
            return True
        except (OSError, SyntaxError, ValueError):
            return False

    def validate(self, data: bytes, original_name: str) -> ValidatedImage | None:
        # 载体和还原结果分别通过同一准入规则。
        validated = self._validate_data(data, original_name)
        if validated is None:
            return None
        if validated.extension != ".gif" or not is_stego_gif(data):
            return validated
        try:
            restored = self._stego_decoder(data)
        except (OSError, ValueError, Image.DecompressionBombError):
            return None
        if restored is None:
            return None
        image = self._validate_data(restored, original_name)
        if image is None:
            return None
        return ValidatedImage(
            image.data,
            image.extension,
            image.width,
            image.height,
            image.file_hash,
            image.original_name,
            1,
            image.is_animated,
        )

    def _validate_data(self, data: bytes, original_name: str) -> ValidatedImage | None:
        # 在完整加载前检查公共字节及尺寸限制。
        admitted, _reason = validate_admission(data)
        if not admitted:
            return None
        extension = extension_for_magic(data)
        if extension is None:
            return None
        try:
            with Image.open(io.BytesIO(data)) as image:
                width, height = image.size
                if not check_dimensions(width, height)[0]:
                    return None
                image.load()
                animated = _try_animation_frames(image)
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            return None
        return ValidatedImage(
            data,
            extension,
            width,
            height,
            hashlib.sha256(data).hexdigest(),
            Path(original_name).stem,
            0,
            animated,
        )
