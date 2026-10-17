import json
from collections import namedtuple
from functools import wraps
from pathlib import Path

from ohmymeme_plugin_sdk import apply_defaults, validate_value

FtpConfig = namedtuple("FtpConfig", "host port user path tls tls_ca tls_protect_data",
                       defaults=("", 21, "", "/", False, "", True))
SECRET_FIELDS = ("password",)


class SyncError(ValueError):
    pass


# 配置 schema 和校验归插件，默认值只从自己的资源读取。
def schema(name="settings.schema.json"):
    return json.loads(Path(__file__).with_name(name).read_text("utf-8"))


# 不接受宿主 Config 或相邻插件的 record，不在错误中输出字段值。
def validate_sync_config(_provider, config):
    if type(config) is not FtpConfig:
        raise SyncError("FTP 配置类型无效")
    for key, default in FtpConfig._field_defaults.items():
        value = getattr(config, key)
        if type(value) is not type(default):
            raise SyncError("FTP 字段类型无效: " + key)
        if isinstance(value, str) and any(ord(char) < 32 for char in value):
            raise SyncError("FTP 字段含控制字符: " + key)
    if not config.host.strip() or not 1 <= config.port <= 65535:
        raise SyncError("FTP 主机或端口未正确配置")
    return config


# 同步会话只读取自己的 settings 快照，密钥不写回完整宿主配置。
def configuration(values):
    try:
        values = apply_defaults(schema(), dict(values))
        validate_value(values, schema())
        config = FtpConfig(**{key: values[key] for key in FtpConfig._fields})
        return validate_sync_config("sync.ftp", config), {
            key: values[key] for key in SECRET_FIELDS
        }
    except Exception:
        raise SyncError("FTP 配置无效，请检查本插件设置") from None


# 所有逃出真实后端的异常去除原 cause，避免网络库回显账号或密钥。
def protect_backend(backend):
    # 每个方法保留自己的调用签名和名称，不生成动态 RPC 动作。
    def protect(method):
        @wraps(method)
        def call(self, *args, **kwargs):
            try:
                return method(self, *args, **kwargs)
            except Exception:
                raise SyncError("FTP 操作失败: " + method.__name__) from None
        return call
    for name in ("connect", "upload_file", "download_file", "list_files",
                 "ensure_remote_dir", "file_exists", "delete_file", "test_connection",
                 "clear_directory_cache", "close"):
        setattr(backend, name, protect(getattr(backend, name)))
    return backend


class Plugin:
    # 工厂构造不连接网络，也不声明不存在的 runtime payload 已可用。
    def __init__(self, backend):
        self.backend = backend

    # SDK2 固定服务和动作声明，不向宿主动态注入 provider 专属 API。
    def register(self, registrar):
        registrar.service("store", self.factory)
        registrar.action("save-settings", self.save_settings)
        registrar.action("test", self.test)

    # 连接选项目前只能为空对象，所有配置来自插件自己的 namespace。
    def factory(self, ctx, arguments):
        if type(arguments) is not dict or arguments:
            raise SyncError("连接选项必须为空对象")
        config, secrets = configuration(ctx.settings)
        return self.backend(config, secrets)

    # keep/set/clear 精确校验后交由通用 config@1 持久化和加密。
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

    # 测试连接始终回收真实 backend；清理异常不得覆盖主错误或泄露密钥。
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
