import json
from collections import namedtuple
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from ohmymeme_plugin_sdk import apply_defaults, validate_value

R2Config = namedtuple(
    "R2Config", "account_id bucket path endpoint region addressing_style "
    "multipart_threshold multipart_part_size",
    defaults=("", "", "", "", "auto", "virtual", 8388608, 5242880),
)
SECRET_FIELDS = ("access_key_id", "secret_access_key")


class SyncError(ValueError):
    pass


# R2 自持 schema 和实现，不通过 S3 插件加载资源。
def schema(name="settings.schema.json"):
    return json.loads(Path(__file__).with_name(name).read_text("utf-8"))


# 显式 endpoint 可选，缺省使用账号派生的 R2 endpoint 和 auto region。
def validate_sync_config(_provider, config):
    if type(config) is not R2Config:
        raise SyncError("R2 配置类型无效")
    for key, default in R2Config._field_defaults.items():
        value = getattr(config, key)
        if type(value) is not type(default):
            raise SyncError("R2 字段类型无效: " + key)
        if isinstance(value, str) and any(ord(char) < 32 for char in value):
            raise SyncError("R2 字段含控制字符: " + key)
        if type(value) is int and value <= 0:
            raise SyncError("R2 数值超出范围: " + key)
    if not config.account_id or not config.bucket.strip() or not all(
        char.isascii() and (char.isalnum() or char in "_-")
        for char in config.account_id
    ) or config.addressing_style not in ("virtual", "path"):
        raise SyncError("R2 账号、桶或地址风格配置无效")
    if config.endpoint:
        try:
            parsed = urlparse(config.endpoint)
            valid = (parsed.scheme in ("http", "https") and parsed.hostname
                     and not parsed.username and not parsed.password
                     and not parsed.query and not parsed.fragment
                     and (parsed.port is None or 0 < parsed.port <= 65535))
        except ValueError:
            valid = False
        if not valid:
            raise SyncError("R2 endpoint 无效")
    return config


# 每个连接持有本插件自己的不可变配置和独立凭据字典。
def configuration(values):
    try:
        values = apply_defaults(schema(), dict(values))
        validate_value(values, schema())
        config = R2Config(**{key: values[key] for key in R2Config._fields})
        return validate_sync_config("sync.r2", config), {
            key: values[key] for key in SECRET_FIELDS
        }
    except Exception:
        raise SyncError("R2 配置无效，请检查本插件设置") from None


# 不把 SDK 原始异常、嵌套 cause 或响应正文送出插件边界。
def protect_backend(backend):
    # 装饰器仅约束本包真实 backend 的公开端口方法。
    def protect(method):
        @wraps(method)
        def call(self, *args, **kwargs):
            try:
                return method(self, *args, **kwargs)
            except Exception:
                raise SyncError("R2 操作失败: " + method.__name__) from None
        return call
    for name in ("connect", "upload_file", "download_file", "list_files",
                 "ensure_remote_dir", "file_exists", "delete_file", "test_connection",
                 "clear_directory_cache", "close"):
        setattr(backend, name, protect(getattr(backend, name)))
    return backend


class Plugin:
    # 构造不探测 boto 安装或网络，缺 payload 由宿主静态状态拒绝。
    def __init__(self, backend):
        self.backend = backend

    # 服务 ID 不依赖宿主同步类型表。
    def register(self, registrar):
        registrar.service("store", self.factory)
        registrar.action("save-settings", self.save_settings)
        registrar.action("test", self.test)

    # 只读取 ctx.settings，不接受宿主完整 Config。
    def factory(self, ctx, arguments):
        if type(arguments) is not dict or arguments:
            raise SyncError("连接选项必须为空对象")
        config, secrets = configuration(ctx.settings)
        return self.backend(config, secrets)

    # 配置提交使用 config@1 的显式密钥 set/clear/keep 协议。
    def save_settings(self, ctx, arguments):
        try:
            validate_value(arguments, schema("patch.schema.json"))
            for key in SECRET_FIELDS:
                if key in arguments:
                    value = arguments[key]
                    expected = ({"operation", "value"}
                                if value["operation"] == "set" else {"operation"})
                    if set(value) != expected:
                        raise ValueError
            return ctx.call("config@1", "patch", {"patch": arguments})
        except Exception:
            raise SyncError("设置保存失败，请检查字段和密钥操作") from None

    # 连接测试与关闭都在插件内完成，不把原始网络异常返回 UI。
    def test(self, ctx, arguments):
        backend = None
        result = {"ok": False, "error": "连接测试失败，请检查本插件配置和网络"}
        try:
            backend = self.factory(ctx, arguments)
            backend.connect()
            backend.test_connection()
            result = {"ok": True, "error": ""}
        except Exception:
            pass
        finally:
            if backend is not None:
                try:
                    backend.close()
                except Exception:
                    result = {"ok": False, "error": "连接资源清理失败"}
        return result
