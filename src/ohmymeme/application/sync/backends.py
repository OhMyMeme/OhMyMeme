import copy
import json
import logging
import shutil
import sys
import tempfile
import threading
import uuid
from pathlib import Path

from ohmymeme.domain.paths import is_safe_filename
from ohmymeme.domain.sync_targets import connection_id, enabled_connections

logger = logging.getLogger(__name__)


def close_backend(backend):
    # 已有异常时保留首个错误；未排空的 staging 由 owner 回收。
    active_error = sys.exc_info()[0] is not None
    try:
        backend.close()
    except Exception:
        if not active_error:
            raise
        logger.warning("对象存储关闭失败，保留原异常", exc_info=True)


class SyncError(RuntimeError):
    pass


# 连接选择只包含不透明服务引用，不解释插件设置或读取密钥。
def connection(cfg, target=None):
    if target is None:
        value = cfg.get("sync_connection")
    else:
        if not isinstance(target, str):
            raise SyncError("同步目标无效")
        try:
            identity = json.loads(target)
        except (ValueError, RecursionError):
            raise SyncError("同步目标无效") from None
        if (
            not isinstance(identity, list)
            or len(identity) != 2
            or any(not isinstance(part, str) or not part for part in identity)
        ):
            raise SyncError("同步目标无效")
        key = tuple(identity)
        value = next(
            (
                entry
                for entry in enabled_connections(cfg)
                if connection_id(entry) == key
            ),
            None,
        )
        if value is None:
            raise SyncError("同步目标未启用或不存在")
    if not value:
        raise SyncError("同步连接未配置")
    if (
        not isinstance(value, dict)
        or set(value) != {"plugin_id", "service_id", "arguments"}
        or not isinstance(value["plugin_id"], str)
        or not value["plugin_id"]
        or not isinstance(value["service_id"], str)
        or not value["service_id"]
        or not isinstance(value["arguments"], dict)
    ):
        raise SyncError("同步连接配置无效")
    if target is None and cfg.get("sync_targets") is not None:
        encoded = json.dumps(value, sort_keys=True)
        if not any(
            encoded == json.dumps(entry, sort_keys=True)
            for entry in enabled_connections(cfg)
        ):
            raise SyncError("默认同步连接未启用或配置已变化")
    return copy.deepcopy(value)


class ObjectStoreBackend:
    # 每个适配器持有独立连接和 staging，worker 租约由整个同步操作的 owner 持有。
    def __init__(self, owner, arguments=None):
        self._lock = threading.RLock()
        self._closed = False
        self._workspace = Path(owner.scope.workspace)
        self._staging = Path(
            tempfile.mkdtemp(prefix="object-store-", dir=self._workspace)
        )
        try:
            self._session = owner.open(arguments=arguments or {})
        except Exception:
            raise SyncError("对象存储会话创建失败") from None

    # 同一连接串行化；错误只暴露固定方法名，不保留插件异常参数。
    def _call(self, method, arguments=None):
        if self._closed:
            raise SyncError("对象存储会话已关闭")
        try:
            return self._session.call(method, arguments=arguments or {}, timeout=60)
        except Exception:
            raise SyncError("对象存储调用失败: " + method) from None

    # 不把 truthy 的畸形结果当作已提交的传输或删除。
    def _boolean(self, value, method):
        if type(value) is not bool:
            raise SyncError("对象存储返回类型无效: " + method)
        return value

    # 临时文件名不携带宿主持久路径，每个文件和会话使用独立位置。
    def _stage(self):
        if self._closed:
            raise SyncError("对象存储会话已关闭")
        path = self._staging / uuid.uuid4().hex
        return path, path.relative_to(self._workspace).as_posix()

    # 所有对象存储连接每轮均清目录缓存，无协议分支。
    def connect(self):
        with self._lock:
            try:
                result = self._call("connect")
                if result is False:
                    raise SyncError("对象存储连接失败")
                self._call("clear_directory_cache")
                return result
            except Exception:
                try:
                    self.close()
                except Exception:
                    logger.warning("对象存储连接失败后的关闭也失败", exc_info=True)
                raise

    # RPC 返回前保留文件；超时等异常交给 owner 排空进程后统一回收。
    def upload_file(self, local_path, remote_path):
        return self._upload_file(local_path, remote_path)

    # 最终索引复用现有连接与 staging，保留独立的收尾时限。
    def upload_final_index(self, local_path, remote_path, deadline):
        return self._upload_file(local_path, remote_path, deadline=deadline)

    # 暂存文件在确认 RPC 已返回后才回收。
    def _upload_file(self, local_path, remote_path, *, deadline=None):
        with self._lock:
            staged, relative = self._stage()
            try:
                shutil.copyfile(local_path, staged)
            except OSError:
                staged.unlink(missing_ok=True)
                return False
            arguments = {"path": relative, "key": remote_path}
            if deadline is None:
                result = self._call("upload_file", arguments)
            else:
                try:
                    result = self._session.finish_upload(arguments, deadline)
                except Exception as error:
                    reason = (
                        str(error)
                        if type(error) is RuntimeError
                        and str(error) in {"service_stopping", "service_finish_timeout"}
                        else type(error).__name__
                    )
                    raise SyncError(f"远端索引收尾上传失败（{reason}）") from None
            staged.unlink(missing_ok=True)
            return self._boolean(result, "upload_file")

    # 只把成功的普通 staging 文件复制到宿主指定位置。
    def download_file(self, remote_path, local_path):
        with self._lock:
            staged, relative = self._stage()
            result = self._boolean(
                self._call("download_file", {"key": remote_path, "path": relative}),
                "download_file",
            )
            if not result:
                staged.unlink(missing_ok=True)
                return False
            try:
                if staged.is_symlink() or not staged.resolve().is_relative_to(
                    self._workspace.resolve()
                ):
                    raise SyncError("对象存储下载路径无效")
                target = Path(local_path)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(staged, target)
                return True
            except OSError:
                return False
            finally:
                staged.unlink(missing_ok=True)

    # 不允许未知行类型或危险 basename 进入宿主差异和删除算法。
    def list_files(self, prefix):
        with self._lock:
            names = self._call("list_files", {"prefix": prefix})
            if not isinstance(names, list):
                raise SyncError("对象存储返回类型无效: list_files")
            return [
                name
                for name in names
                if is_safe_filename(name)
                and not any(ord(char) < 32 or char in ':<>"|?*' for char in name)
            ]

    # namespace 只由图库算法定义，底层 prefix 归插件所有。
    def ensure_remote_dir(self, prefix):
        with self._lock:
            return self._call("ensure_remote_dir", {"prefix": prefix})

    # 存在性必须为真实布尔值，不代选其他服务。
    def file_exists(self, key):
        with self._lock:
            return self._boolean(self._call("file_exists", {"key": key}), "file_exists")

    # 删除失败与结果不确定仍由图库同步算法复核。
    def delete_file(self, key):
        with self._lock:
            return self._boolean(self._call("delete_file", {"key": key}), "delete_file")

    # 探测调用不传宿主配置或密钥。
    def test_connection(self):
        with self._lock:
            result = self._call("test_connection")
            if result is False:
                raise SyncError("对象存储连接测试失败")
            return result

    # 公共无害方法允许每轮主动丢弃连接缓存。
    def clear_directory_cache(self):
        with self._lock:
            return self._call("clear_directory_cache")

    # 先排空连接，再回收 staging；关闭失败留给 owner 的树级租约兜底。
    def close(self):
        with self._lock:
            if self._closed:
                return
            try:
                self._session.close()
            except Exception:
                raise SyncError("对象存储会话关闭失败") from None
            self._closed = True
            shutil.rmtree(self._staging)


# 保留算法既有调用形状；生产必须显式绑定工厂，绝不按配置拼接 provider。
def get_backend(cfg=None, registry=None, enabled=None, runtime=None):
    factory = getattr(runtime, "backend_factory", None)
    if not callable(factory):
        raise SyncError("对象存储服务未绑定")
    return factory()
