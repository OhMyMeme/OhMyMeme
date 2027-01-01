"""通用表情提取执行器：格式校验、导出、批量入库与进度回报。"""

import hashlib
import inspect
import json
import logging
import math
import os
import tempfile
import unicodedata
import zipfile
from collections.abc import Mapping
from pathlib import Path

logger = logging.getLogger(__name__)

_BATCH_LIMIT = 32
_MAX_ITEM_BYTES = 64 * 1024 * 1024
_MAX_PIXELS = 16_000_000
_COPY_CHUNK = 1024 * 1024
_PENDING_BYTES = 128 * 1024 * 1024
_MAX_NAME_CHARS = 80
_MAX_ID_CHARS = 100
_MAX_DIR_CHARS = 80
_METADATA_NAME = "metadata.json"
_DEFAULT_ARCHIVE_NAME = "memes.zip"
_FORBIDDEN_CHARS = frozenset('<>:"/\\|?*')
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_KNOWN_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")
_PIL_EXTS = {
    ".png": "PNG",
    ".jpg": "JPEG",
    ".gif": "GIF",
    ".webp": "WEBP",
    ".bmp": "BMP",
}
_PIL_EXTS = {fmt: ext for ext, fmt in _PIL_EXTS.items()}


# 单个条目不满足提取协议。
class _ItemError(Exception):
    pass


# 写入过程中收到取消请求。
class _Cancelled(Exception):
    pass


# 按文件头识别受支持的真实图片格式。
def _sniff_image(head):
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head.startswith(b"BM"):
        return ".bmp"
    return ""


# 校验文件头并解码验证图片内容，返回真实扩展名。
def _validate_image(path):
    with open(path, "rb") as f:
        ext = _sniff_image(f.read(16))
    if not ext:
        raise _ItemError("不是受支持的图片格式")
    try:
        from PIL import Image
    except Exception:
        return ext
    import warnings

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(path) as img:
                if _PIL_EXTS.get(img.format) != ext:
                    raise _ItemError("图片内容与文件头格式不一致")
                width, height = img.size
                if width <= 0 or height <= 0 or width * height > _MAX_PIXELS:
                    raise _ItemError("图片像素尺寸超出安全限制")
                img.verify()
            with Image.open(path) as img:
                img.load()
    except _ItemError:
        raise
    except Exception as exc:
        raise _ItemError(f"图片内容无效：{exc}") from None
    return ext


# 流式计算文件 SHA-256。
def _hash_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(_COPY_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


# 尽力删除临时文件。
def _unlink_quiet(path):
    if path is None:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


# 判断路径是否为符号链接或 Windows junction。
def _is_link(path):
    if path.is_symlink():
        return True
    checker = getattr(path, "is_junction", None)
    return bool(checker()) if callable(checker) else False


# 生成跨平台安全的文件名或目录名片段。
def _sanitize_component(text, max_chars, max_bytes=200):
    text = unicodedata.normalize("NFC", str(text))
    chars = []
    for ch in text:
        if ord(ch) < 32 or ord(ch) == 127 or ch in _FORBIDDEN_CHARS:
            chars.append("_")
        else:
            chars.append(ch)
    text = "".join(chars).strip().strip(" .")
    if len(text) > max_chars:
        text = text[:max_chars].rstrip(" .")
    text = _fit_utf8_bytes(text, max_bytes)
    if not text:
        return ""
    if text.split(".", 1)[0].rstrip(" ").upper() in _RESERVED_NAMES:
        text = "_" + text
    return text


# 按 UTF-8 字节上限截断文本，避免多字节文件名超过文件系统限制。
def _fit_utf8_bytes(text, max_bytes):
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore").rstrip(" .")


# 去掉名称末尾的图片扩展名，便于按真实格式重新拼接。
def _strip_known_ext(name):
    lower = name.lower()
    for ext in _KNOWN_EXTS:
        if lower.endswith(ext) and len(name) > len(ext):
            return name[: -len(ext)]
    return name


# 把来源标识类字段归一为去空白的字符串。
def _as_text(value):
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray, memoryview)):
        try:
            value = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return ""
    return str(value).strip()


# 读取从 1 开始的整数序号，非法值返回 None 以便回退位置序号。
def _parse_order(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer() and value >= 1:
            return int(value)
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.isdecimal():
            number = int(text)
            return number if number >= 1 else None
    return None


# 归一化后的单条提取结果。
class _Item:

    __slots__ = (
        "path",
        "data",
        "name",
        "source_id",
        "pack_name",
        "pack_id",
        "order",
        "keywords",
        "metadata",
        "size",
    )


# 校验提取条目的互斥来源与可选元数据字段。
def _normalize_item(raw):
    if not isinstance(raw, Mapping):
        raise _ItemError("条目必须是字典")
    item = _Item()
    raw_path = raw.get("path")
    raw_data = raw.get("data")
    if raw_path is not None and raw_data is not None:
        raise _ItemError("path 与 data 只能提供一个")
    if raw_path is None and raw_data is None:
        raise _ItemError("缺少 path 或 data")
    item.path = None
    item.data = None
    item.size = 0
    if raw_path is not None:
        if not isinstance(raw_path, (str, os.PathLike)):
            raise _ItemError("path 必须为文件路径")
        try:
            path_text = os.fspath(raw_path)
            if isinstance(path_text, bytes):
                path_text = os.fsdecode(path_text)
            path = Path(path_text)
            if not path.is_file():
                raise _ItemError("path 不存在或不是常规文件")
            size = path.stat().st_size
        except _ItemError:
            raise
        except (OSError, ValueError) as exc:
            raise _ItemError(f"path 无法读取：{exc}") from None
        if size <= 0:
            raise _ItemError("文件为空")
        if size > _MAX_ITEM_BYTES:
            raise _ItemError("文件超过单项大小限制")
        item.path = str(path)
        item.size = size
    else:
        try:
            view = memoryview(raw_data)
        except TypeError:
            raise _ItemError("data 必须为 bytes 类似对象") from None
        size = view.nbytes
        if size <= 0:
            raise _ItemError("data 为空")
        if size > _MAX_ITEM_BYTES:
            raise _ItemError("data 超过单项大小限制")
        item.data = raw_data
        item.size = size
    name = raw.get("name")
    if name is None:
        name = ""
    elif not isinstance(name, str):
        raise _ItemError("name 必须为字符串")
    item.name = name.strip()
    item.source_id = _as_text(raw.get("source_id"))
    item.pack_name = _as_text(raw.get("pack_name"))
    item.pack_id = _as_text(raw.get("pack_id"))
    item.order = _parse_order(raw.get("order"))
    item.keywords = raw.get("keywords")
    if item.keywords is None:
        item.keywords = []
    item.metadata = raw.get("metadata")
    if item.metadata is None:
        item.metadata = {}
    return item


# 把元数据转成可 JSON 序列化的纯值副本。
def _json_safe(value):
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))
    except Exception:
        return str(value)


# 集中维护计数、状态与回调，进度快照始终是完整字典。
class _RunState:

    def __init__(self, should_stop, on_progress, on_log):
        self.should_stop = should_stop
        self.on_progress = on_progress
        self.on_log = on_log
        self.status = "running"
        self.total_hint = None
        self.processed = 0
        self.exported = 0
        self.imported = 0
        self.duplicates = 0
        self.failed = 0
        self.rejected = 0
        self.cancelled = False
        self.output_dir = ""
        self.errors = []
        self.warnings = []
        self.message = ""

    # 返回当前进度与统计的独立快照。
    def snapshot(self):
        total = self.processed if self.total_hint is None else self.total_hint
        if total < self.processed:
            total = self.processed
        return {
            "status": self.status,
            "total": total,
            "processed": self.processed,
            "exported": self.exported,
            "imported": self.imported,
            "duplicates": self.duplicates,
            "failed": self.failed,
            "rejected": self.rejected,
            "cancelled": self.cancelled,
            "output_dir": self.output_dir,
            "errors": list(self.errors),
            "warnings": list(self.warnings[-100:]),
            "message": self.message,
        }

    # 安全调用进度回调，观察者异常不影响任务。
    def emit_progress(self):
        if self.on_progress is None:
            return
        try:
            self.on_progress(self.snapshot())
        except Exception:
            logger.debug("提取进度回调异常", exc_info=True)

    # 安全调用日志回调。
    def emit_log(self, text):
        if self.on_log is None:
            logger.info("%s", text)
            return
        try:
            self.on_log(text)
        except Exception:
            logger.debug("提取日志回调异常", exc_info=True)


class ExtractionContext:
    """提取器上下文：来源参数、临时目录、取消查询与回报方法。"""

    def __init__(self, state, options, temp_dir):
        self.options = options
        self.temp_dir = temp_dir
        self._state = state

    def cancelled(self):
        """查询是否已请求取消。"""
        checker = self._state.should_stop
        return bool(checker()) if checker is not None else False

    def set_total(self, n):
        """设置来源预计条目总数并推送进度。"""
        try:
            total = int(n)
        except (TypeError, ValueError):
            raise ValueError("set_total 需要非负整数") from None
        self._state.total_hint = max(0, total)
        self._state.emit_progress()

    def log(self, msg):
        """输出普通日志。"""
        self._state.emit_log(str(msg))

    def warning(self, msg):
        """记录一条用户可见警告并推送进度。"""
        text = str(msg)
        self._state.warnings.append(text)
        self._state.emit_log("警告：" + text)
        self._state.emit_progress()

    def stage(self, text):
        """设置当前阶段说明并推送进度快照。"""
        self._state.message = str(text)
        self._state.emit_progress()

    def error(self, msg):
        """记录一条来源侧单项失败并继续。"""
        text = str(msg)
        state = self._state
        state.failed += 1
        state.processed += 1
        state.errors.append(text)
        state.emit_log("错误：" + text)
        state.emit_progress()


# 导出到目录，保证不覆盖已有文件与大小写重名。
class _FolderExporter:

    def __init__(self, root, preserve_names, mark_names, group_by_pack, cancel):
        self.root = Path(root)
        self.preserve_names = preserve_names
        self.mark_names = mark_names
        self.group_by_pack = group_by_pack
        self.cancel = cancel
        self.names_cache = {}
        self.pack_dirs = {}
        self.dir_owners = {}

    # 读取并缓存目录内已有名称（统一大小写折叠）。
    def _names_in(self, directory):
        key = str(directory)
        names = self.names_cache.get(key)
        if names is None:
            names = set()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        names.add(entry.name.casefold())
            except OSError:
                pass
            self.names_cache[key] = names
        return names

    # 分配包目录，不同包的身份映射到不同目录。
    def _pack_dir(self, pack_name, pack_id):
        if not self.group_by_pack:
            return ""
        if pack_id:
            ident = ("id", pack_id)
        elif pack_name:
            ident = ("name", pack_name)
        else:
            return ""
        if ident in self.pack_dirs:
            return self.pack_dirs[ident]
        base = (
            _sanitize_component(pack_name, _MAX_DIR_CHARS)
            or _sanitize_component(pack_id, _MAX_DIR_CHARS)
            or "pack"
        )
        display = base
        index = 2
        while True:
            owner = self.dir_owners.get(display.casefold())
            if owner is not None and owner != ident:
                display = f"{base}_{index}"
                index += 1
                continue
            full = self.root / display
            if display.casefold() in self._names_in(self.root) and not full.is_dir():
                display = f"{base}_{index}"
                index += 1
                continue
            if _is_link(full):
                try:
                    resolved = full.resolve(strict=True)
                    inside = resolved.is_dir() and resolved.is_relative_to(
                        self.root.resolve()
                    )
                except OSError:
                    inside = False
                if not inside:
                    raise _ItemError("包目录是指向导出目录之外的链接")
                break
            if full.exists() and not full.is_dir():
                display = f"{base}_{index}"
                index += 1
                continue
            break
        (self.root / display).mkdir(exist_ok=True)
        self._names_in(self.root).add(display.casefold())
        self.dir_owners[display.casefold()] = ident
        self.pack_dirs[ident] = display
        return display

    # 把源字节复制到唯一的目标文件。
    def add(self, src, stem, ext, item):
        stem = _fit_utf8_bytes(stem, max(16, 235 - len(ext.encode("utf-8"))))
        pack = self._pack_dir(item.pack_name, item.pack_id)
        directory = self.root / pack if pack else self.root
        directory.mkdir(parents=True, exist_ok=True)
        names = self._names_in(directory)
        index = 1
        while True:
            name = f"{stem}{ext}" if index == 1 else f"{stem}_{index}{ext}"
            folded = name.casefold()
            index += 1
            if folded in names or (not pack and folded in self.dir_owners):
                continue
            dest = directory / name
            try:
                fd = os.open(
                    dest,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                    0o666,
                )
            except FileExistsError:
                names.add(folded)
                continue
            except (PermissionError, IsADirectoryError):
                if not dest.is_dir():
                    raise
                names.add(folded)
                continue
            names.add(folded)
            try:
                with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
                    while True:
                        if self.cancel():
                            raise _Cancelled()
                        chunk = inp.read(_COPY_CHUNK)
                        if not chunk:
                            break
                        out.write(chunk)
            except BaseException:
                _unlink_quiet(dest)
                names.discard(folded)
                raise
            return {"filename": name, "pack": pack, "path": str(dest)}

    # 按需写入无路径元数据清单，不覆盖已有同名文件。
    def finalize(self, data):
        if data is None:
            return
        names = self._names_in(self.root)
        stem = Path(_METADATA_NAME).stem
        ext = Path(_METADATA_NAME).suffix
        index = 1
        while True:
            name = f"{stem}{ext}" if index == 1 else f"{stem}_{index}{ext}"
            folded = name.casefold()
            index += 1
            if folded in names:
                continue
            dest = self.root / name
            try:
                fd = os.open(
                    dest,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                    0o666,
                )
            except FileExistsError:
                names.add(folded)
                continue
            names.add(folded)
            try:
                with os.fdopen(fd, "wb") as out:
                    out.write(data)
            except BaseException:
                _unlink_quiet(dest)
                names.discard(folded)
                raise
            return


# 导出到新建 ZIP 归档，条目按原字节直接存储。
class _ZipExporter:

    def __init__(self, root, archive_name, preserve_names, mark_names, group_by_pack):
        self.root = Path(root)
        name = Path(str(archive_name or _DEFAULT_ARCHIVE_NAME)).name
        name = _sanitize_component(name, 80) or _DEFAULT_ARCHIVE_NAME
        if not name.lower().endswith(".zip"):
            name += ".zip"
        stem = name[:-4].rstrip(" .") or "memes"
        index = 1
        while True:
            candidate = self.root / (
                f"{stem}.zip" if index == 1 else f"{stem}_{index}.zip"
            )
            try:
                fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                    0o666,
                )
            except FileExistsError:
                index += 1
                continue
            os.close(fd)
            break
        self.archive_path = candidate
        try:
            self.zf = zipfile.ZipFile(
                candidate, "w", compression=zipfile.ZIP_STORED, allowZip64=True
            )
        except BaseException:
            _unlink_quiet(candidate)
            raise
        self.preserve_names = preserve_names
        self.mark_names = mark_names
        self.group_by_pack = group_by_pack
        self.names = {}
        self.pack_dirs = {}
        self.dir_owners = {}

    # 在归档命名空间内分配包目录。
    def _pack_dir(self, pack_name, pack_id):
        if not self.group_by_pack:
            return ""
        if pack_id:
            ident = ("id", pack_id)
        elif pack_name:
            ident = ("name", pack_name)
        else:
            return ""
        if ident in self.pack_dirs:
            return self.pack_dirs[ident]
        base = (
            _sanitize_component(pack_name, _MAX_DIR_CHARS)
            or _sanitize_component(pack_id, _MAX_DIR_CHARS)
            or "pack"
        )
        display = base
        index = 2
        while True:
            owner = self.dir_owners.get(display.casefold())
            if (
                (owner is not None and owner != ident)
                or display.casefold() in self.names.get("", set())
                or display.casefold() == _METADATA_NAME.casefold()
            ):
                display = f"{base}_{index}"
                index += 1
                continue
            break
        self.dir_owners[display.casefold()] = ident
        self.pack_dirs[ident] = display
        return display

    # 把源文件写入归档的唯一相对名称。
    def add(self, src, stem, ext, item):
        stem = _fit_utf8_bytes(stem, max(16, 235 - len(ext.encode("utf-8"))))
        pack = self._pack_dir(item.pack_name, item.pack_id)
        names = self.names.setdefault(pack.casefold(), set())
        index = 1
        while True:
            name = f"{stem}{ext}" if index == 1 else f"{stem}_{index}{ext}"
            folded = name.casefold()
            index += 1
            if folded in names or (not pack and folded in self.dir_owners):
                continue
            arcname = f"{pack}/{name}" if pack else name
            self.zf.write(src, arcname, compress_type=zipfile.ZIP_STORED)
            names.add(folded)
            return {"filename": name, "pack": pack, "path": "", "arcname": arcname}

    # 写入归档内元数据清单并关闭归档。
    def finalize(self, data):
        if self.zf is None:
            return
        try:
            if data is not None:
                self.zf.writestr(_METADATA_NAME, data, compress_type=zipfile.ZIP_STORED)
        finally:
            self.zf.close()
            self.zf = None


# 校验运行选项并补齐默认值。
def _normalize_options(options):
    if not isinstance(options, Mapping):
        raise ValueError("options 必须为字典")
    mode = options.get("mode", "import")
    if mode not in ("import", "export", "both"):
        raise ValueError("mode 必须为 import、export 或 both")
    output_format = options.get("output_format", "folder")
    if output_format not in ("folder", "zip"):
        raise ValueError("output_format 必须为 folder 或 zip")
    exporting = mode in ("export", "both")
    importing = mode in ("import", "both")
    root = None
    if exporting:
        output_dir = options.get("output_dir")
        if output_dir is None or not str(output_dir).strip():
            raise ValueError("导出模式需要 output_dir")
        if not isinstance(output_dir, (str, os.PathLike)):
            raise ValueError("output_dir 必须为目录路径")
        root = Path(output_dir)
    source_options = options.get("source_options")
    if source_options is None:
        source_options = {}
    if not isinstance(source_options, dict):
        raise ValueError("source_options 必须为字典")
    archive_name = options.get("archive_name") or options.get("zip_name")
    if not archive_name:
        archive_name = _DEFAULT_ARCHIVE_NAME
    return {
        "mode": mode,
        "export": exporting,
        "import": importing,
        "format": output_format,
        "root": root,
        "source_options": source_options,
        "preserve_names": bool(options.get("preserve_names", True)),
        "mark_names": bool(options.get("mark_names", False)),
        "group_by_pack": bool(options.get("group_by_pack", True)),
        "skip_duplicates": bool(options.get("skip_duplicates", True)),
        "include_metadata": bool(options.get("include_metadata", False)),
        "archive_name": str(archive_name),
    }


# 判断入库回调是否接受第三个 pack_names 参数。
def _batch_accepts_pack_names(fn):
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    if any(p.kind == p.VAR_POSITIONAL for p in params):
        return True
    pos = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return len(pos) >= 3


# 一次提取任务的全部运行状态。
class _ExtractionRun:

    def __init__(self, extractor, cfg, import_batch, state):
        self.extractor = extractor
        self.cfg = cfg
        self.import_batch = import_batch
        self._batch_pack_names = _batch_accepts_pack_names(import_batch)
        self.state = state
        self.iterator = None
        self.tempdir = None
        self.temp_dir = None
        self.context = None
        self.exporter = None
        self.seq = 0
        self.seen = set()
        self.pending = []
        self.pending_bytes = 0
        self.manifest_entries = []
        if cfg["export"]:
            state.output_dir = str(cfg["root"])

    # 查询外部取消信号并在触发时更新状态。
    def _cancelled(self):
        checker = self.state.should_stop
        if checker is not None and checker():
            self.state.cancelled = True
            self.state.status = "cancelled"
            return True
        return False

    # 创建导出目录并打开对应的目录或 ZIP 导出器。
    def _setup_output(self):
        root = self.cfg["root"]
        root.mkdir(parents=True, exist_ok=True)
        if not root.is_dir():
            raise NotADirectoryError(f"导出目录不可用：{root}")
        if self.cfg["format"] == "folder":
            self.exporter = _FolderExporter(
                root,
                self.cfg["preserve_names"],
                self.cfg["mark_names"],
                self.cfg["group_by_pack"],
                self._cancelled,
            )
        else:
            self.exporter = _ZipExporter(
                root,
                self.cfg["archive_name"],
                self.cfg["preserve_names"],
                self.cfg["mark_names"],
                self.cfg["group_by_pack"],
            )
            self.state.emit_log(f"导出归档：{self.exporter.archive_path}")

    # 按保留名称、标记名称与来源标识生成安全文件名主干。
    def _build_stem(self, item, seq, digest):
        if self.cfg["mark_names"]:
            ident = _sanitize_component(item.source_id, _MAX_ID_CHARS) or digest
            if item.name:
                safe = _sanitize_component(_strip_known_ext(item.name), _MAX_NAME_CHARS)
                if safe:
                    ordinal = item.order if item.order is not None else seq
                    prefix = f"{ordinal:03d}_[有名]"
                    tail = f"__{ident[:8]}"
                    budget = 235 - len((prefix + tail).encode("utf-8"))
                    safe = _fit_utf8_bytes(safe, max(16, budget))
                    return f"{prefix}{safe}{tail}"
            return _fit_utf8_bytes(f"[无名]{ident}", 235)
        if self.cfg["preserve_names"] and item.name:
            safe = _sanitize_component(_strip_known_ext(item.name), _MAX_NAME_CHARS)
            if safe:
                return _fit_utf8_bytes(safe, 220)
        if item.source_id:
            safe = _sanitize_component(
                _strip_known_ext(item.source_id), _MAX_NAME_CHARS
            )
            if safe:
                return safe
        return f"meme_{seq:03d}"

    # 把 data 分块写入任务临时目录，返回可反复读取的路径。
    def _spool_data(self, data, seq):
        fd, name = tempfile.mkstemp(
            prefix=f"item_{seq:05d}_", suffix=".part", dir=self.temp_dir
        )
        path = Path(name)
        try:
            with os.fdopen(fd, "wb") as out:
                view = memoryview(data)
                if view.ndim != 1 or view.format != "B":
                    view = view.cast("B")
                for offset in range(0, len(view), _COPY_CHUNK):
                    if self._cancelled():
                        raise _Cancelled()
                    out.write(view[offset : offset + _COPY_CHUNK])
        except BaseException:
            _unlink_quiet(path)
            raise
        return path

    # 把来源路径流式复制到任务临时目录并加真实扩展名，取得宿主快照。
    def _spool_path(self, src, seq, ext):
        fd, name = tempfile.mkstemp(
            prefix=f"item_{seq:05d}_", suffix=ext, dir=self.temp_dir
        )
        path = Path(name)
        total = 0
        try:
            with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
                while True:
                    if self._cancelled():
                        raise _Cancelled()
                    chunk = inp.read(_COPY_CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > _MAX_ITEM_BYTES:
                        raise _ItemError("文件超过单项大小限制")
                    out.write(chunk)
        except BaseException:
            _unlink_quiet(path)
            raise
        return path

    # 生成不含任何本地路径的清单条目。
    def _manifest_entry(self, item, info, digest, ext, seq):
        return {
            "order": item.order if item.order is not None else seq,
            "name": item.name,
            "source_id": item.source_id,
            "pack_name": item.pack_name,
            "pack_id": item.pack_id,
            "keywords": _json_safe(item.keywords),
            "metadata": _json_safe(item.metadata),
            "filename": info["filename"],
            "pack": info["pack"],
            "sha256": digest,
            "size": item.size,
            "format": ext.lstrip("."),
        }

    # 记录单项失败并推进进度，不中断后续条目。
    def _fail_item(self, seq, message):
        state = self.state
        state.failed += 1
        state.processed += 1
        text = f"第 {seq} 项：{message}"
        state.errors.append(text)
        state.emit_log("错误：" + text)
        state.emit_progress()

    # 处理单条结果：校验、去重、导出并加入入库批次。
    def _handle(self, raw, seq):
        item = _normalize_item(raw)
        temp_path = None
        try:
            if item.data is not None:
                temp_path = self._spool_data(item.data, seq)
                item.data = None
                src = temp_path
            else:
                src = Path(item.path)
            if self._cancelled():
                raise _Cancelled()
            ext = _validate_image(src)
            if temp_path is not None:
                renamed = temp_path.with_suffix(ext)
                try:
                    os.replace(temp_path, renamed)
                except OSError as exc:
                    raise _ItemError(f"临时文件扩展名修正失败：{exc}") from None
                temp_path = renamed
                src = renamed
            digest = _hash_file(src)
            if self.cfg["skip_duplicates"] and digest in self.seen:
                self.state.duplicates += 1
                self.state.processed += 1
                self.state.emit_progress()
                return
            stem = self._build_stem(item, seq, digest)
            info = None
            if self.cfg["export"]:
                info = self.exporter.add(src, stem, ext, item)
                self.state.exported += 1
            if self.cfg["import"]:
                if self.cfg["export"] and self.cfg["format"] == "folder":
                    imp_path = info["path"]
                    temp_for_batch = None
                else:
                    if temp_path is not None:
                        imp_path = str(temp_path)
                        temp_for_batch = temp_path
                        temp_path = None
                    else:
                        spooled = self._spool_path(src, seq, ext)
                        imp_path = str(spooled)
                        temp_for_batch = spooled
                self.pending.append(
                    {
                        "path": imp_path,
                        "name": item.name,
                        "pack_name": getattr(item, "pack_name", "") or "",
                        "temp": temp_for_batch,
                    }
                )
                if temp_for_batch is not None:
                    self.pending_bytes += os.path.getsize(imp_path)
            if info is not None and self.cfg["include_metadata"]:
                self.manifest_entries.append(
                    self._manifest_entry(item, info, digest, ext, seq)
                )
            self.seen.add(digest)
            self.state.processed += 1
            self.state.emit_progress()
            if self.cfg["import"] and (
                len(self.pending) >= _BATCH_LIMIT
                or self.pending_bytes >= _PENDING_BYTES
            ):
                self._flush()
        finally:
            if temp_path is not None:
                _unlink_quiet(temp_path)

    # 把当前待入库批次交给回调并核对返回条数。
    def _flush(self):
        if not self.pending:
            return
        batch = self.pending
        self.pending = []
        self.pending_bytes = 0
        state = self.state
        try:
            if self.import_batch is None:
                raise TypeError("未提供 import_batch")
            if self._batch_pack_names:
                result = self.import_batch(
                    [entry["path"] for entry in batch],
                    [entry["name"] for entry in batch],
                    [entry["pack_name"] for entry in batch],
                )
            else:
                result = self.import_batch(
                    [entry["path"] for entry in batch],
                    [entry["name"] for entry in batch],
                )
            if not isinstance(result, dict):
                raise TypeError("import_batch 未返回结果字典")
            ids = result.get("ids")
            if ids is None:
                ids = []
            if not isinstance(ids, (list, tuple)):
                raise TypeError("import_batch 结果的 ids 必须为列表")
            imported = len(ids)
            duplicates = _nonneg(result.get("skipped_dup", 0))
            rejected = _nonneg(result.get("rejected", 0))
            missing = len(batch) - imported - duplicates - rejected
            state.imported += imported
            state.duplicates += duplicates
            state.rejected += rejected
            if missing > 0:
                state.failed += missing
                text = f"入库批次有 {missing} 项未返回结果"
                state.errors.append(text)
                state.emit_log("错误：" + text)
        except Exception as exc:
            state.failed += len(batch)
            text = f"入库批次失败：{exc}"
            state.errors.append(text)
            state.emit_log("错误：" + text)
        finally:
            for entry in batch:
                if entry.get("temp") is not None:
                    _unlink_quiet(entry["temp"])
            state.emit_progress()

    # 关闭来源生成器，释放其持有资源。
    def _close_iterator(self):
        iterator = self.iterator
        self.iterator = None
        if iterator is None:
            return
        closer = getattr(iterator, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception as exc:
                self.state.emit_log(f"警告：关闭提取流失败：{exc}")

    # 记录收尾阶段输出错误。
    def _output_error(self, message):
        self.state.errors.append(message)
        self.state.emit_log("错误：" + message)
        if not self.state.cancelled:
            self.state.status = "error"

    # 关闭导出器并按需写入元数据清单。
    def _finalize_output(self):
        if self.exporter is None:
            return
        data = None
        if self.cfg["include_metadata"]:
            try:
                document = {
                    "version": 1,
                    "count": len(self.manifest_entries),
                    "items": self.manifest_entries,
                }
                text = json.dumps(document, ensure_ascii=False, indent=2)
                data = text.encode("utf-8", "backslashreplace")
            except Exception as exc:
                self._output_error(f"生成元数据清单失败：{exc}")
        try:
            self.exporter.finalize(data)
        except Exception as exc:
            self._output_error(f"写入导出结果失败：{exc}")

    # 清理任务临时目录。
    def _cleanup_temp(self):
        if self.tempdir is None:
            return
        try:
            self.tempdir.cleanup()
        except Exception as exc:
            self.state.emit_log(f"警告：清理临时目录失败：{exc}")
        self.tempdir = None

    # 迭代来源并逐项处理，单项异常不终止后续条目。
    def _process(self):
        produced = self.extractor(self.context)
        if produced is None:
            raise TypeError("提取器未返回迭代流")
        self.iterator = iter(produced)
        while True:
            if self._cancelled():
                break
            try:
                raw = next(self.iterator)
            except StopIteration:
                break
            self.seq += 1
            seq = self.seq
            if self._cancelled():
                break
            try:
                self._handle(raw, seq)
            except _Cancelled:
                self.state.cancelled = True
                self.state.status = "cancelled"
                break
            except _ItemError as exc:
                self._fail_item(seq, str(exc))
            except Exception as exc:
                message = str(exc) or type(exc).__name__
                self._fail_item(seq, message)
        # 来源可能因 context.cancelled() 主动 return，StopIteration 后再确认一次
        self._cancelled()

    # 执行任务并返回最终快照。
    def run(self):
        state = self.state
        state.emit_progress()
        if self._cancelled():
            state.emit_progress()
            return state.snapshot()
        try:
            self.tempdir = tempfile.TemporaryDirectory(prefix="ohmm_extract_")
            self.temp_dir = Path(self.tempdir.name)
            self.context = ExtractionContext(
                state, self.cfg["source_options"], self.temp_dir
            )
            if self.cfg["export"]:
                self._setup_output()
            self._process()
        except _Cancelled:
            state.cancelled = True
        except Exception as exc:
            if not state.cancelled:
                state.status = "error"
                message = str(exc) or type(exc).__name__
                text = f"提取失败：{message}"
                state.errors.append(text)
                state.emit_log("错误：" + text)
        finally:
            try:
                self._flush()
            except Exception as exc:
                self._output_error(f"入库收尾失败：{exc}")
            self._close_iterator()
            self._finalize_output()
            self._cleanup_temp()
        if state.cancelled:
            state.status = "cancelled"
        elif state.status != "error":
            state.status = "completed"
        state.message = ""
        state.emit_progress()
        return state.snapshot()


# 把回调计数规范为非负整数。
def _nonneg(value):
    if value is None:
        return 0
    number = int(value)
    if number < 0:
        raise ValueError("计数不能为负")
    return number


def run_extraction(
    extractor,
    options,
    *,
    import_batch=None,
    on_progress=None,
    should_stop=None,
    on_log=None,
):
    """运行提取流，按选项导出和/或批量入库，返回最终状态与统计。"""
    cfg = _normalize_options(options)
    if not callable(extractor):
        raise TypeError("extractor 必须可调用")
    if cfg["import"] and not callable(import_batch):
        raise ValueError("入库模式需要可调用的 import_batch")
    if should_stop is not None and not callable(should_stop):
        raise TypeError("should_stop 必须可调用或为 None")
    state = _RunState(should_stop, on_progress, on_log)
    run = _ExtractionRun(extractor, cfg, import_batch, state)
    return run.run()
