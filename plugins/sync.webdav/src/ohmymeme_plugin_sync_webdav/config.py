import json
from collections import namedtuple
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from ohmymeme_plugin_sdk import apply_defaults, validate_value

WebDAVConfig = namedtuple("WebDAVConfig", "url user path timeout ca_file",
                          defaults=("", "", "", 30, ""))
SECRET_FIELDS = ("password",)


class SyncError(ValueError):
    pass


# 网络设置及默认值只消费本插件 wheel 内的 JSON schema。
def schema(name="settings.schema.json"):
    return json.loads(Path(__file__).with_name(name).read_text("utf-8"))


# 保留认证、CA 和 timeout 校验，拒绝内嵌凭据和 URL 查询串。
def validate_sync_config(_provider, config):
    if type(config) is not WebDAVConfig:
        raise SyncError("WebDAV 配置类型无效")
    for key, default in WebDAVConfig._field_defaults.items():
        value = getattr(config, key)
        if type(value) is not type(default):
            raise SyncError("WebDAV 字段类型无效: " + key)
        if isinstance(value, str) and any(ord(char) < 32 for char in value):
            raise SyncError("WebDAV 字段含控制字符: " + key)
    try:
        parsed = urlparse(config.url)
        valid = (parsed.scheme in ("http", "https") and parsed.hostname
                 and not parsed.username and not parsed.password and not parsed.query
                 and not parsed.fragment
                 and (parsed.port is None or 0 < parsed.port <= 65535))
    except ValueError:
        valid = False
    if not valid or config.timeout <= 0:
        raise SyncError("WebDAV URL 或超时配置无效")
    return config


# 明文密码来自本 namespace 的单次快照，不借宿主凭据访问器。
def configuration(values):
    try:
        values = apply_defaults(schema(), dict(values))
        validate_value(values, schema())
        config = WebDAVConfig(**{key: values[key] for key in WebDAVConfig._fields})
        return validate_sync_config("sync.webdav", config), {
            key: values[key] for key in SECRET_FIELDS
        }
    except Exception:
        raise SyncError("WebDAV 配置无效，请检查本插件设置") from None


# 保留插件已生成的安全中文诊断，不暴露 urllib 的 URL、认证或 cause。
def protect_backend(backend):
    # 固定方法集合与 object-store 端口一致。
    def protect(method):
        @wraps(method)
        def call(self, *args, **kwargs):
            try:
                return method(self, *args, **kwargs)
            except Exception:
                raise SyncError("WebDAV 操作失败: " + method.__name__) from None
        return call
    for name in ("connect", "upload_file", "download_file", "list_files",
                 "ensure_remote_dir", "file_exists", "delete_file", "test_connection",
                 "clear_directory_cache", "close"):
        setattr(backend, name, protect(getattr(backend, name)))
    return backend


class Plugin:
    # 入口零参数工厂只绑定本包实现，不执行网络请求。
    def __init__(self, backend):
        self.backend = backend

    # 保存和测试是插件动作，传输方法只经固定服务协议调用。
    def register(self, registrar):
        registrar.service("store", self.factory)
        registrar.action("save-settings", self.save_settings)
        registrar.action("test", self.test)

    # 参数不承载配置或任意执行指令。
    def factory(self, ctx, arguments):
        if type(arguments) is not dict or arguments:
            raise SyncError("连接选项必须为空对象")
        config, secrets = configuration(ctx.settings)
        return self.backend(config, secrets)

    # 密钥操作原样交给宿主通用加密设置存储。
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

    # 显式测试 PROPFIND 权限并确保关闭认证派生状态。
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
