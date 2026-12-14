# -*- coding: utf-8 -*-
# 本文件改编自 GPL-3.0 项目 QQFavoriteExtract：
#   https://github.com/VanillaNahida/QQFavoriteExtract
#   （作者：香草味的纳西妲，nahida1027@126.com）
# 原始文件：main_gui.py（v1.4.3）
# 改动：移除 PyQt5 UI 依赖与 sys.exit/QMessageBox，进度/日志改为回调接口；
#       修复 read_file_with_correct_encoding 中 is_content_valid 的字符范围判断 bug；
#       扩展名修正改为纯魔数检测（兼容无扩展名文件）。
# 本文件按 GNU GPL v3 协议分发，完整协议见 https://www.gnu.org/licenses/gpl-3.0.txt

"""QQNT 本地收藏表情提取（可复用模块）

从 PC 版 QQ（QQNT）本地缓存提取收藏表情：定位用户数据目录 -> 复制表情文件 ->
按文件头魔数修正扩展名。进度/日志通过回调接口输出，不依赖任何 UI 框架；
复制逐文件容错，输出目录需显式 overwrite 才允许写入已存在的目录。
"""

import configparser
import json
import os
import shutil
import time
import urllib.request
from pathlib import Path

from ohmymeme_plugin_sdk import TaskCancelled

# QQNT 用户数据配置文件（默认路径）
DEFAULT_INI_PATH = r"C:\Users\Public\Documents\Tencent\QQ\UserDataInfo.ini"

# 文件头魔数 -> 扩展名
FILE_SIGNATURES = {
    "jpg": (b"\xff\xd8\xff", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1"),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "gif": (b"GIF87a", b"GIF89a"),
    "bmp": (b"BM",),
    "tiff": (b"II*\x00", b"MM\x00*"),
    "webp": (b"RIFF",),
    "ico": (b"\x00\x00\x01\x00", b"\x00\x00\x02\x00"),
    "psd": (b"8BPS",),
    "svg": (b"<?xml", b"<svg"),
    "heic": (b"ftypheic", b"ftypheix", b"ftyphevc", b"ftyphevx"),
    "avif": (b"ftypavif", b"ftypavis"),
}

# 编码尝试顺序（UTF-8 优先；GB18030 覆盖 GBK）
_PRIORITY_ENCODINGS = [
    "utf-8-sig",
    "utf-8",
    "utf-16",
    "gb18030",
    "gbk",
    "big5",
    "latin-1",
    "ascii",
]


def is_content_valid(content, min_chinese=1):
    """内容是否包含至少一个中文字符（避免把乱码当有效解码）"""
    chinese = sum("\u4e00" <= char <= "\u9fff" for char in content)
    return chinese >= min_chinese


def read_file_with_correct_encoding(file_path, target_string="[UserDataSet]"):
    """按候选编码逐一严格解码，返回首个命中目标字符串的有效编码，失败返回 None"""
    try:
        with open(file_path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    for enc in _PRIORITY_ENCODINGS:
        try:
            content = data.decode(enc, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue
        if target_string not in content:
            continue
        if is_content_valid(content) or all(ord(char) < 128 for char in content):
            return enc
    return None


def get_userdata_save_path(ini_path=DEFAULT_INI_PATH):
    """从配置文件读取 UserDataSavePath，失败返回 None"""
    enc = read_file_with_correct_encoding(ini_path)
    if not enc:
        return None
    config = configparser.ConfigParser(interpolation=None)
    try:
        config.read(ini_path, encoding=enc)
        return config.get("UserDataSet", "UserDataSavePath", fallback=None)
    except (configparser.Error, OSError):
        return None


def _documents(folder, fallback):
    # 读取 Windows 实际文档位置，兼容用户迁移和 OneDrive 重定向。
    if os.name == "nt":
        import ctypes

        location = ctypes.create_unicode_buffer(260)
        try:
            status = ctypes.windll.shell32.SHGetFolderPathW(
                None, folder | 0x4000, None, 0, location
            )
            if status == 0 and Path(location.value).is_absolute():
                return Path(location.value)
        except OSError:
            pass
    return fallback


def _default_paths():
    # 只探测安装声明中的固定位置，不创建目录或扫描整个用户目录。
    documents = _documents(5, Path.home() / "Documents")
    ini = None
    if os.name == "nt":
        public = _documents(0x2E, Path(DEFAULT_INI_PATH).parents[2])
        ini = public / "Tencent" / "QQ" / "UserDataInfo.ini"
    return documents / "Tencent Files", ini


def _is_link(path):
    # 跳过可能将扫描重定向到授权根之外的链接和 Windows junction。
    path = Path(path)
    return path.is_symlink() or path.is_junction()


def get_numeric_subdirectories(parent_dir):
    """返回目录下纯数字命名的子目录列表"""
    if _is_link(parent_dir):
        return []
    try:
        return [
            name
            for name in os.listdir(parent_dir)
            if name.isascii()
            and name.isdigit()
            and not _is_link(Path(parent_dir) / name)
            and (Path(parent_dir) / name).is_dir()
        ]
    except OSError:
        return []


def get_emoji_dir(userdata_save_path, qq_number):
    """返回指定 QQ 号的收藏表情缓存目录"""
    if not str(qq_number).isascii() or not str(qq_number).isdigit():
        raise ValueError("QQ 号必须为数字")
    return os.path.join(
        userdata_save_path,
        str(qq_number),
        "nt_qq",
        "nt_data",
        "Emoji",
        "personal_emoji",
        "Ori",
    )


def get_available_qq_numbers(userdata_save_path=None, ini_path=DEFAULT_INI_PATH):
    """返回存在表情缓存目录的可用 QQ 号列表"""
    if userdata_save_path is None:
        userdata_save_path = get_userdata_save_path(ini_path)
    if not userdata_save_path:
        return []
    return [
        name
        for name in get_numeric_subdirectories(userdata_save_path)
        if _local_emoji_dir(userdata_save_path, name)
    ]


def _local_emoji_dir(root, qq_number):
    # 逐段拒绝目录链接，防止检查授权目录外的账号或缓存。
    path = Path(get_emoji_dir(root, qq_number))
    current = Path(root)
    if _is_link(current):
        return None
    for part in path.relative_to(current).parts:
        current /= part
        if _is_link(current) or not current.is_dir():
            return None
    return path


def get_extract_status(
    ini_path=DEFAULT_INI_PATH, userdata_save_path=None, nickname_lookup=None
):
    """探测提取环境，返回 {ok,error,message,userdata_save_path,accounts}"""
    if userdata_save_path is None:
        userdata_save_path = get_userdata_save_path(ini_path)
    if not userdata_save_path:
        return {
            "ok": False,
            "error": "config",
            "message": "无法读取配置文件或缺少 UserDataSavePath: " + ini_path,
            "userdata_save_path": "",
            "accounts": [],
        }
    if _is_link(userdata_save_path) or not os.path.isdir(userdata_save_path):
        return {
            "ok": False,
            "error": "path_missing",
            "message": "用户数据目录不存在: " + userdata_save_path,
            "userdata_save_path": userdata_save_path,
            "accounts": [],
        }
    accounts = []
    for qq in get_numeric_subdirectories(userdata_save_path):
        emoji_dir = _local_emoji_dir(userdata_save_path, qq)
        if emoji_dir is None:
            continue
        # 打开面板时忽略不可读或刚被 QQ 清理的缓存，继续检测其他账号。
        try:
            count = sum(
                1
                for path in emoji_dir.iterdir()
                if not _is_link(path) and path.is_file()
            )
        except OSError:
            continue
        accounts.append(
            {
                "qq": qq,
                "nickname": nickname_lookup(qq) if nickname_lookup else "",
                "count": count,
            }
        )
    return {
        "ok": True,
        "error": "",
        "message": "",
        "userdata_save_path": userdata_save_path,
        "accounts": accounts,
    }


def sanitize_filename(name):
    """移除 Windows 文件名非法字符"""
    for char in '<>:"/\\|?*':
        name = name.replace(char, "")
    return name.strip()


def copy_directory_with_progress(
    src,
    dst,
    image_only=False,
    should_stop=None,
    on_progress=None,
    on_error=None,
    on_log=None,
):
    """递归复制目录，逐文件容错（失败跳过继续）；返回 {total,copied,failed,skipped}"""
    if not os.path.isdir(src):
        raise FileNotFoundError("源目录不存在: " + src)
    os.makedirs(dst, exist_ok=True)
    todo = []
    skipped = 0
    for root, dirs, fnames in os.walk(src):
        if should_stop and should_stop():
            return {"total": len(todo), "copied": 0, "failed": 0, "skipped": skipped}
        dirs[:] = [
            name for name in dirs if not _is_link(os.path.join(root, name))
        ]
        for name in fnames:
            if should_stop and should_stop():
                return {
                    "total": len(todo),
                    "copied": 0,
                    "failed": 0,
                    "skipped": skipped,
                }
            path = os.path.join(root, name)
            if _is_link(path):
                skipped += 1
                continue
            if image_only and not get_actual_extension(path):
                skipped += 1
                continue
            todo.append((root, name))
    total = len(todo)
    done = failed = 0
    for root, name in todo:
        if should_stop and should_stop():
            if on_log:
                on_log("复制已取消")
            break
        rel = os.path.relpath(root, src)
        dest_dir = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(dest_dir, exist_ok=True)
        src_file = os.path.join(root, name)
        dest_file = os.path.join(dest_dir, name)
        try:
            shutil.copy2(src_file, dest_file)
        except OSError as e:
            failed += 1
            try:
                os.unlink(dest_file)
            except OSError:
                pass
            if on_error:
                on_error(src_file, str(e))
            continue
        done += 1
        if on_progress:
            on_progress(done, total, src_file, dest_file)
    if on_log:
        on_log("复制完成：成功 %d，失败 %d，跳过 %d" % (done, failed, skipped))
    return {"total": total, "copied": done, "failed": failed, "skipped": skipped}


def get_actual_extension(file_path):
    """按文件头魔数判断真实扩展名，未知返回 None"""
    try:
        with open(file_path, "rb") as f:
            header = f.read(16)
    except OSError:
        return None
    for ext, sigs in FILE_SIGNATURES.items():
        for sig in sigs:
            if not header.startswith(sig):
                continue
            if ext == "webp" and header[8:12] != b"WEBP":
                continue
            return ext
    return None


def correct_file_extension(file_path, on_log=None):
    """按魔数修正单个文件扩展名（兼容无扩展名文件），重命名成功返回 True"""
    actual_ext = get_actual_extension(file_path)
    if not actual_ext:
        return False
    base, cur_ext = os.path.splitext(file_path)
    if cur_ext and cur_ext.lower() == "." + actual_ext:
        return False
    new_path = base + "." + actual_ext
    if os.path.exists(new_path):
        return False
    try:
        os.rename(file_path, new_path)
    except OSError as e:
        if on_log:
            on_log("重命名失败: %s" % e)
        return False
    if on_log:
        on_log(
            "重命名: %s -> %s"
            % (os.path.basename(file_path), os.path.basename(new_path))
        )
    return True


def batch_correct_extensions(directory, on_log=None, check_cancelled=None):
    """递归修正目录内所有文件的扩展名，返回 {total,renamed,unrecognized}"""
    total = renamed = unrecognized = 0
    for root, dirs, files in os.walk(directory):
        for name in files:
            if check_cancelled:
                check_cancelled()
            path = os.path.join(root, name)
            total += 1
            if not get_actual_extension(path):
                unrecognized += 1
                continue
            if correct_file_extension(path, on_log):
                renamed += 1
    return {"total": total, "renamed": renamed, "unrecognized": unrecognized}


def _clear_dir(path):
    """清空目录内容（保留目录本身）"""
    for entry in os.scandir(path):
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry.path)
        else:
            os.unlink(entry.path)


def extract_qq_emojis(
    qq_number,
    output_dir,
    userdata_save_path=None,
    ini_path=DEFAULT_INI_PATH,
    image_only=False,
    overwrite=False,
    should_stop=None,
    on_progress=None,
    on_error=None,
    on_log=None,
):
    """提取指定 QQ 号的收藏表情到 output_dir，返回统计 dict；失败抛异常"""
    if userdata_save_path is None:
        userdata_save_path = get_userdata_save_path(ini_path)
    if not userdata_save_path:
        raise RuntimeError("无法从配置文件获取用户数据保存路径: " + ini_path)
    emoji_dir = _local_emoji_dir(userdata_save_path, qq_number)
    if emoji_dir is None:
        raise FileNotFoundError("未找到该账号的表情缓存目录")
    source = emoji_dir.resolve()
    if _is_link(output_dir):
        raise ValueError("输出目录不能是符号链接或目录联接")
    target = Path(output_dir).resolve()
    if source == target or source in target.parents or target in source.parents:
        raise ValueError("输出目录不能与源表情目录相同或互为上下级")
    if os.path.exists(output_dir) and not overwrite:
        try:
            non_empty = bool(os.listdir(output_dir))
        except OSError:
            non_empty = True
        if non_empty:
            raise FileExistsError("输出目录已存在且非空: " + output_dir)
    elif overwrite and os.path.isdir(output_dir):
        _clear_dir(output_dir)
    os.makedirs(output_dir, exist_ok=True)
    if on_log:
        on_log("复制表情文件到: " + output_dir)
    copied = copy_directory_with_progress(
        str(emoji_dir),
        output_dir,
        image_only,
        should_stop,
        on_progress,
        on_error,
        on_log,
    )
    if should_stop and should_stop():
        return {"output_dir": output_dir, **copied, "renamed": 0, "unrecognized": 0}
    ext_res = batch_correct_extensions(output_dir, on_log, should_stop)
    result = {
        "output_dir": output_dir,
        "total": copied["total"],
        "copied": copied["copied"],
        "failed": copied["failed"],
        "skipped": copied["skipped"],
        "renamed": ext_res["renamed"],
        "unrecognized": ext_res["unrecognized"],
    }
    if on_log:
        on_log(
            "完成：复制 %d/%d，失败 %d，修正扩展名 %d，未识别 %d"
            % (
                copied["copied"],
                copied["total"],
                copied["failed"],
                ext_res["renamed"],
                ext_res["unrecognized"],
            )
        )
    return result


# 昵称仅经插件自身网络和命名空间 KV 缓存，不调用宿主专属能力。
def get_user_nickname(context, qq_number, *, allow_network=False):
    key = "nickname-" + str(qq_number)
    cached = context.call("storage@1", "get", {"key": key}).get("value")
    now = int(time.time())
    if (
        isinstance(cached, dict)
        and type(cached.get("username_expire_time")) in (int, float)
        and cached["username_expire_time"] > now
        and isinstance(cached.get("name"), str)
    ):
        return cached.get("name", "")
    if not allow_network:
        return ""
    context.check_cancelled()
    try:
        request = urllib.request.Request(
            "https://uapis.cn/api/v1/social/qq/userinfo?qq=" + str(qq_number),
            headers={"User-Agent": "OhMyMeme-QQNT-plugin"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            data = response.read(65537)
        payload = json.loads(data.decode("utf-8")) if len(data) <= 65536 else {}
        name = payload.get("nickname", "") if isinstance(payload, dict) else ""
        if not isinstance(name, str):
            return ""
    except (OSError, ValueError):
        return ""
    context.check_cancelled()
    if name:
        context.call(
            "storage@1",
            "put",
            {"key": key, "value": {"name": name, "username_expire_time": now + 3600}},
        )
    return name


# 目录命名策略完整归插件；昵称不可生成特殊目录或越过所选父目录。
def get_default_output_dir(base, qq_number, nickname=""):
    display = nickname + "（" + str(qq_number) + "）" if nickname else str(qq_number)
    return Path(base) / (sanitize_filename(display).strip(". ")[:100] + "_提取的表情")


class QQNTProvider:
    # 每个动作显式注册 SDK2，worker 不需要宿主类或邻包。
    def register(self, registrar):
        registrar.action("inspect", self.inspect)
        registrar.action("pick-path", self.pick_path)
        registrar.action("import", self.run_import)
        registrar.action("export", self.run_export)

    # 手选目录优先，检测、昵称、导入和导出使用同一默认目录。
    def _source(self, context):
        grant = context.settings.get("userdata_path", "")
        root = context.resolve_path(grant, "read") if grant else str(_default_paths()[0])
        return {"userdata_save_path": root}

    # INI 只提供自定义目录提示，不跟随其内容访问其他位置。
    def _ini_status(self, context, root):
        grant = context.settings.get("ini_path", "")
        if grant:
            ini = Path(context.resolve_path(grant, "read"))
        else:
            ini = _default_paths()[1]
            if ini is None:
                return "", ""
            if any(_is_link(item) for item in (ini.parent.parent, ini.parent, ini)):
                return str(ini), ""
        if (not grant and context.settings.get("userdata_path")) or not ini.is_file():
            return str(ini), ""
        candidate = get_userdata_save_path(str(ini))
        if candidate and Path(candidate) != Path(root):
            return str(ini), candidate
        return str(ini), ""

    # 普通探测只读本地；昵称查询只允许显式指定当前授权下的单个账号。
    def inspect(self, context, arguments):
        source = self._source(context)
        qq_number = arguments.get("qq_number")
        if arguments.get("fetch_nicknames") is True and qq_number:
            if not _local_emoji_dir(source["userdata_save_path"], qq_number):
                raise ValueError("请重新检测并选择授权目录中的账号")
            return {
                "nickname": get_user_nickname(context, qq_number, allow_network=True)
            }
        result = get_extract_status(**source)
        try:
            result["ini_path"], result["candidate_path"] = self._ini_status(
                context, source["userdata_save_path"]
            )
        except TaskCancelled:
            raise
        except (OSError, RuntimeError, ValueError, KeyError):
            # 可选配置不可用时保留已检测出的目录和账号。
            result.update(ini_path="", candidate_path="")
        if not result["accounts"] and not context.settings.get("userdata_path"):
            result["message"] = "默认目录中未找到表情缓存，请选择 QQ 用户数据目录。"
        return result

    # 用户手动选择 INI 或数据根，不将用户路径当宿主路径。
    def pick_path(self, context, arguments):
        key = arguments["field"]
        options = {"kind": "directory", "mode": "read", "setting": key}
        if key == "ini_path":
            options.update(
                kind="file",
                title="选择 QQ 用户数据配置文件",
                filters=["INI 文件 (*.ini)", "所有文件 (*.*)"],
            )
        else:
            options["title"] = "选择 QQ 用户数据目录"
        result = context.call("dialog@1", "pick_path", options, timeout=110)
        grants = result.get("grants", [])
        if not grants:
            return {"cancelled": True}
        grant = grants[0]["grant_id"]
        path = Path(context.resolve_path(grant, "read"))
        if not path.is_absolute() or _is_link(path):
            return {"error": "所选配置文件或数据目录无效"}
        candidate = get_userdata_save_path(str(path)) if key == "ini_path" else ""
        if (key == "ini_path" and not candidate) or (
            key == "userdata_path" and not path.is_dir()
        ):
            return {"error": "所选配置文件或数据目录无效"}
        context.call("config@1", "patch", {"patch": {key: grant}})
        return {
            "display_path": grants[0]["display_path"],
            "candidate_path": candidate,
        }

    # 两种用途共享提取算法，任务的取消、进度由 SDK2 提供。
    def _extract(self, context, arguments, output):
        context.check_cancelled()
        result = extract_qq_emojis(
            arguments["qq_number"],
            str(output),
            **self._source(context),
            image_only=arguments.get("image_only", False),
            overwrite=arguments.get("overwrite", False),
            should_stop=lambda: (context.check_cancelled() or False),
            on_progress=lambda done, total, src, dst: context.report(
                {
                    "status": "copying",
                    "progress": int(done * 80 / total) if total else 0,
                    "message": "复制中 %d/%d" % (done, total),
                }
            ),
            on_error=lambda src, message: context.log(
                "warning", "复制失败: " + message
            ),
        )
        context.check_cancelled()
        return result

    # 图库导入不接受最终输出目录，只使用任务工作区。
    def run_import(self, context, arguments):
        try:
            root = Path(context.workspace).resolve()
            result = self._extract(context, arguments, root / "qqnt")
            result.pop("output_dir", None)
            ids, rejected = [], 0
            paths = sorted(
                path
                for path in (root / "qqnt").rglob("*")
                if path.is_file() and not path.is_symlink()
            )
            for offset in range(0, len(paths), 20):
                context.check_cancelled()
                items = [
                    {
                        "path": path.relative_to(root).as_posix(),
                        "original_name": path.stem,
                    }
                    for path in paths[offset : offset + 20]
                ]
                imported = context.call(
                    "library.import@1", "import_batch", {"items": items}
                )
                if (
                    type(imported) is not dict
                    or type(imported.get("imported_ids")) is not list
                    or any(type(value) is not int for value in imported["imported_ids"])
                    or type(imported.get("rejected")) is not int
                    or imported["rejected"] < 0
                ):
                    raise ValueError("invalid_import_result")
                ids.extend(imported["imported_ids"])
                rejected += imported["rejected"]
                context.report(
                    {
                        "status": "importing",
                        "message": "正在导入图库",
                        "progress": 80
                        + int(min(offset + 20, len(paths)) * 20 / len(paths)),
                    }
                )
            context.check_cancelled()
            result.update(
                imported_ids=ids,
                rejected=rejected,
                copied=len(ids),
                skipped=result["skipped"] + rejected,
                status="done",
                progress=100,
                message="导入完成",
            )
            context.report(result)
            return result
        except TaskCancelled:
            context.report({"status": "cancelled", "message": "已取消"})
            raise
        except Exception as error:
            context.report(
                {
                    "status": "error",
                    "message": "提取失败",
                    "error_code": "qqnt_import_failed",
                    "error": str(error),
                }
            )
            raise

    # 导出路径仅来自本次原生对话框，写入前仍由提取器复核源目录边界。
    def run_export(self, context, arguments):
        try:
            return self._export(context, arguments)
        except TaskCancelled:
            context.report({"status": "cancelled", "message": "已取消"})
            raise
        except Exception as error:
            context.report(
                {
                    "status": "error",
                    "message": "导出失败",
                    "error_code": "qqnt_export_failed",
                    "error": str(error),
                }
            )
            raise

    # 仅在当前动作作用域选择并消费外部输出路径。
    def _export(self, context, arguments):
        context.check_cancelled()
        selected = context.call(
            "dialog@1",
            "pick_path",
            {"kind": "directory", "mode": "write", "lifetime": "operation",
             "title": "选择 QQNT 导出的父目录"},
        ).get("grants", [])
        if not selected:
            return {"status": "cancelled", "message": "未选择导出位置"}
        base = Path(context.resolve_path(selected[0]["grant_id"], "write"))
        if not base.is_absolute() or not base.is_dir():
            raise ValueError("导出父目录无效")
        name = (
            get_user_nickname(context, arguments["qq_number"])
            if arguments.get("fetch_nickname") is True
            else ""
        )
        output = get_default_output_dir(base, arguments["qq_number"], name)
        result = self._extract(context, arguments, output)
        result.update(status="done", progress=100, message="导出完成")
        context.report(result)
        return result


def create_plugin():
    # 工厂始终返回独立实例。
    return QQNTProvider()
