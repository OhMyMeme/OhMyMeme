"""图片准入的单一策略：魔数、文件大小与像素上限。"""

MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 单张图片字节上限（20 MiB）
MAX_EDGE_PX = 2560  # 最长边像素上限（超过 2K）
MAX_PIXELS = MAX_EDGE_PX * MAX_EDGE_PX  # 总像素上限

STEGO_MAGIC = b"STG3"

_MAGIC_EXTENSIONS = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"BM", ".bmp"),
)
_GIF_MAGIC = (b"GIF87a", b"GIF89a")
# 标记只可能在 GIF 流之后的尾部；探测窗口与准入字节上限一致，超限输入不会被整份扫描
_STEGO_TAIL_BYTES = MAX_IMAGE_BYTES


def extension_for_magic(data: bytes) -> str | None:
    """按文件头返回规范扩展名；未知类型返回 None。"""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    for magic, extension in _MAGIC_EXTENSIONS:
        if data.startswith(magic):
            return extension
    return None


def is_supported_image(data: bytes) -> bool:
    # 仅看魔数，不做解码
    return extension_for_magic(data) is not None


def is_stego_gif(data: bytes) -> bool:
    """判断 GIF 尾部是否带 STG3 标记，只在受限尾部窗口内从后向前查找。"""
    if not data.startswith(_GIF_MAGIC):
        return False
    start = max(0, len(data) - _STEGO_TAIL_BYTES)
    return data.rfind(STEGO_MAGIC, start) != -1


def validate_admission(data: bytes) -> tuple[bool, str]:
    """返回 (是否准入, 原因)；原因取 empty/too_large/unsupported_type。"""
    if not data:
        return False, "empty"
    if len(data) > MAX_IMAGE_BYTES:
        return False, "too_large"
    if not is_supported_image(data):
        return False, "unsupported_type"
    return True, ""


def check_dimensions(width: int, height: int) -> tuple[bool, str]:
    """返回 (尺寸是否准入, 原因)；原因取 invalid_dimensions/too_large。"""
    if width <= 0 or height <= 0:
        return False, "invalid_dimensions"
    if width > MAX_EDGE_PX or height > MAX_EDGE_PX or width * height > MAX_PIXELS:
        return False, "too_large"
    return True, ""
