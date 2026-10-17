import json
from collections import namedtuple
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from ohmymeme_plugin_sdk import apply_defaults, validate_value

S3Config = namedtuple(
    "S3Config", "endpoint region bucket path addressing_style signature_version "
    "multipart_threshold multipart_part_size",
    defaults=("", "", "", "", "virtual", "s3", 8388608, 5242880),
)
SECRET_FIELDS = ("access_key", "secret_key")


class SyncError(ValueError):
    pass


# schema 资源随本插件 wheel 分发，不从宿主或 S3 邻包读取。
def schema(name="settings.schema.json"):
    return json.loads(Path(__file__).with_name(name).read_text("utf-8"))


# 保留 OSS SigV2 默认值和可切换的地址/签名风格。
def validate_sync_config(_provider, config):
    if type(config) is not S3Config:
        raise SyncError("S3 配置类型无效")
    for key, default in S3Config._field_defaults.items():
        value = getattr(config, key)
        if type(value) is not type(default):
            raise SyncError("S3 字段类型无效: " + key)
        if isinstance(value, str) and any(ord(char) < 32 for char in value):
            raise SyncError("S3 字段含控制字符: " + key)
        if type(value) is int and value <= 0:
            raise SyncError("S3 数值超出范围: " + key)
    try:
        parsed = urlparse(config.endpoint)
        valid = (parsed.scheme in ("http", "https") and parsed.hostname
                 and not parsed.username and not parsed.password and not parsed.query
                 and not parsed.fragment
                 and (parsed.port is None or 0 < parsed.port <= 65535))
    except ValueError:
        valid = False
    if (not valid or not config.bucket.strip()
            or config.addressing_style not in ("virtual", "path")
            or config.signature_version not in ("s3", "s3v4")):
        raise SyncError("S3 endpoint、桶或签名配置无效")
    return config


# 凭据显式传入 boto，禁止借用环境变量或默认凭据链。
def configuration(values):
    try:
        values = apply_defaults(schema(), dict(values))
        validate_value(values, schema())
        config = S3Config(**{key: values[key] for key in S3Config._fields})
        return validate_sync_config("sync.s3", config), {
            key: values[key] for key in SECRET_FIELDS
        }
    except Exception:
        raise SyncError("S3 配置无效，请检查本插件设置") from None


# 固定错误文本和抑制 cause，防止 boto 响应回显密钥。
def protect_backend(backend):
    # 仅装饰已有网络端口方法，不注册额外调用入口。
    def protect(method):
        @wraps(method)
        def call(self, *args, **kwargs):
            try:
                return method(self, *args, **kwargs)
            except Exception:
                raise SyncError("S3 操作失败: " + method.__name__) from None
        return call
    for name in ("connect", "upload_file", "download_file", "list_files",
                 "ensure_remote_dir", "file_exists", "delete_file", "test_connection",
                 "clear_directory_cache", "close"):
        setattr(backend, name, protect(getattr(backend, name)))
    return backend


class Plugin:
    # 激活插件不会导入 boto 或启动网络连接。
    def __init__(self, backend):
        self.backend = backend

    # 会话服务由 SDK2 固定 object-store 协议消费。
    def register(self, registrar):
        registrar.service("store", self.factory)
        registrar.action("save-settings", self.save_settings)
        registrar.action("test", self.test)

    # 配置和明文凭据只来自本插件 settings namespace。
    def factory(self, ctx, arguments):
        if type(arguments) is not dict or arguments:
            raise SyncError("连接选项必须为空对象")
        config, secrets = configuration(ctx.settings)
        return self.backend(config, secrets)

    # 不接受明文字符串覆盖密钥，所有密钥使用显式操作。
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

    # 持久配置保存后测试本连接，任何失败均回收客户端并返回脱敏文本。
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
