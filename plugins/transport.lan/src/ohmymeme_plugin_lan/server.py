import hmac
import json
import os
import platform
import socket
import threading
import time

from ohmymeme_plugin_sdk import TaskCancelled

from . import protocol
from .commands import CommandHandlers
from .transport import LanTransport, get_lan_ip, validate_port

try:
    from cryptography.exceptions import InvalidTag
except ImportError:
    InvalidTag = ValueError

_HANDSHAKE_TIMEOUT = 10
_IDLE_TIMEOUT = 60
_DEVICE_CONFIRM_TIMEOUT = 60
_REPLAY_CACHE_LIMIT = 4096
_REPLAY_TTL_SECONDS = 600
_STATE_MUTATING_COMMANDS = {"push_manifest", "push_file", "send_config"}


class LanServer:
    # 整个 LAN v1 服务归本次 SDK2 serve task，宿主不再持有协议或 socket 代理。
    def __init__(self, context, version):
        self.context = context
        self.version = version
        self._lock = threading.RLock()
        self._report_lock = threading.Lock()
        self._stop = threading.Event()
        self._running = False
        self._transport = None
        self._listeners = set()
        self._sessions = set()
        self._session_waits = set()
        self._threads = []
        self._pending = {}
        self._approved = {}
        self._secret = ""
        self._hostname = ""
        self._port = 0
        self._ip = "127.0.0.1"
        self._start_time = 0
        self._error = ""
        self.allow_secret_config = False
        self._replay_cache = protocol.ReplayCache(
            capacity=_REPLAY_CACHE_LIMIT, ttl_seconds=_REPLAY_TTL_SECONDS
        )
        self._commands = CommandHandlers(self)

    def status(self, status=None):
        # 只投影运行期公开数据，不报告连接密钥、配置或请求载荷。
        with self._lock:
            return {
                "status": status or (
                    "error" if self._error else
                    "running" if self._running else "stopped"
                ),
                "port": self._port, "ip": self._ip,
                "start_time": self._start_time,
                "approved_peers": [dict(item) for item in self._approved.values()],
                "pending_devices": [dict(item) for item in self._pending.values()],
                "allow_secret_config": self.allow_secret_config,
                "last_error": self._error,
            }

    def _publish(self, status=None):
        # 多个会话的进度串行发送，快照不包含审批回调对象。
        with self._report_lock:
            self.context.report(self.status(status))

    def serve(self, allow_secret_config=False):
        # 取消不是完成；finally 中关闭所有资源并 join 后才离开动作。
        validate_port(self.context.settings.get("port", 17852))
        secret = self.context.settings.get("secret", "")
        hostname = self.context.settings.get("hostname", "")
        if type(secret) is not str or type(hostname) is not str:
            raise ValueError("invalid LAN settings")
        if type(allow_secret_config) is not bool:
            raise ValueError("invalid secret sharing flag")
        if protocol.AESGCM is None:
            raise RuntimeError("LAN 已禁用：缺少 cryptography 依赖")
        try:
            self.context.check_cancelled()
            self._publish("starting")
            if allow_secret_config:
                result = self.context.call("dialog@1", "confirm", {
                    "title": "允许 LAN 密钥传输？",
                    "message": (
                        "请勿在公共网络或不信任的网络进行此操作！"
                        "此开关仅本次运行生效；每次密钥导出或写入仍须宿主另行确认。"
                    ),
                }, timeout=_DEVICE_CONFIRM_TIMEOUT)
                self.allow_secret_config = (
                    type(result) is dict and result.get("approved") is True
                )
            self.context.check_cancelled()
            self._secret = secret
            self._hostname = hostname or platform.node()
            self._transport = LanTransport(self.context.settings.get("port", 17852))
            self._transport.open(self._register_listener)
            self.context.check_cancelled()
            self._port = self._transport.port
            self._ip = get_lan_ip()
            self.context.check_cancelled()
            self._start_time = int(time.time())
            with self._lock:
                self._running = True
            self._spawn_thread(self._udp_loop)
            self._spawn_thread(self._tcp_loop)
            self._publish()
            while not self._stop.wait(0.1):
                self.context.check_cancelled()
            self.context.check_cancelled()
        except TaskCancelled:
            self._publish("cancelling")
            raise
        except Exception:
            # 原生或远端异常可能带密钥，进度中只保留稳定说明。
            self._error = "LAN 服务无法启动或监听已断开，请检查端口后重试"
        finally:
            self._shutdown()
            self._publish()
        return self.status()

    def _register_listener(self, listener):
        # 先登记再 bind/listen，启动失败仍可完整回收。
        with self._lock:
            self._listeners.add(listener)

    def _spawn_thread(self, target):
        # 线程启动与停止快照用同一把锁，不留晚启动的孤儿资源。
        def run():
            try:
                target()
            except TaskCancelled:
                self._stop.set()
            except Exception:
                self._listener_failed()

        with self._lock:
            if not self._running or self._stop.is_set():
                return False
            self._threads = [thread for thread in self._threads if thread.is_alive()]
            thread = threading.Thread(target=run, daemon=False)
            self._threads.append(thread)
            try:
                thread.start()
            except BaseException:
                self._threads.remove(thread)
                raise
            return True

    def _shutdown(self):
        # 先禁止新会话、唤醒等待、关闭监听/连接，再逐一等待线程真正退出。
        with self._lock:
            self._running = False
            self._stop.set()
            sessions = tuple(self._sessions)
            waits = tuple(self._session_waits)
            listeners = tuple(self._listeners)
            threads = tuple(self._threads)
            transport, self._transport = self._transport, None
        for wait in waits:
            wait.set()
        for connection in sessions:
            try:
                connection.close()
            except OSError:
                pass
        if transport is not None:
            transport.close()
        else:
            for listener in listeners:
                try:
                    listener.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                listener.close()
        current = threading.current_thread()
        for thread in threads:
            if thread is not current:
                thread.join()
        with self._lock:
            self._listeners.clear()
            self._sessions.clear()
            self._session_waits.clear()
            self._threads.clear()
            self._pending.clear()
            self._approved.clear()
            self._secret = ""
            self._port = 0
            self._start_time = 0
            self.allow_secret_config = False

    def _listener_failed(self):
        # 监听线程不互相 join，由 serve 所属线程统一排空。
        with self._lock:
            if self._running:
                self._error = "LAN 监听已断开"
                self._stop.set()

    def _udp_loop(self):
        # 保持 discover/hello 的字段与多网卡 source pinning。
        transport = self._transport
        while self._running and not self._stop.is_set():
            try:
                discovery = transport.receive_discovery()
            except socket.timeout:
                continue
            except OSError:
                self._listener_failed()
                return
            if discovery is None:
                continue
            address, source = discovery
            reply = {
                "t": "hello", "name": self._hostname,
                "os": platform.system(), "ver": self.version,
                "need_secret": bool(self._secret),
            }
            try:
                transport.send_discovery(
                    json.dumps(reply, ensure_ascii=False).encode("utf-8"),
                    address, source,
                )
            except OSError:
                pass

    def _tcp_loop(self):
        # accepted socket 在握手/阻塞前加入本任务资源清单。
        transport = self._transport
        while self._running and not self._stop.is_set():
            try:
                connection, address = transport.accept()
            except socket.timeout:
                continue
            except OSError:
                self._listener_failed()
                return
            with self._lock:
                admitted = self._running and not self._stop.is_set()
                if admitted:
                    self._sessions.add(connection)
            if not admitted or not self._spawn_thread(
                lambda conn=connection, addr=address: self._handle_conn(conn, addr)
            ):
                connection.close()
                with self._lock:
                    self._sessions.discard(connection)

    def _handle_conn(self, connection, address):
        # 每个会话独占 key、审批 Event、随机 session_id 与退出清理。
        session_id = os.urandom(16).hex()
        confirmed, authorized = threading.Event(), threading.Event()
        with self._lock:
            self._session_waits.add(confirmed)
        try:
            connection.settimeout(_HANDSHAKE_TIMEOUT)
            key = self._handshake(connection)
            if key is None:
                return
            connection.settimeout(_IDLE_TIMEOUT)
            self._session_loop(
                connection, key, confirmed, authorized, session_id, address
            )
        except TaskCancelled:
            self._stop.set()
        except (InvalidTag, OSError, ValueError, UnicodeError):
            pass
        finally:
            with self._lock:
                self._session_waits.discard(confirmed)
                self._sessions.discard(connection)
                self._pending.pop(session_id, None)
                self._approved.pop(session_id, None)
            connection.close()
            self._publish()

    def _handshake(self, connection):
        # 空密钥、challenge/proof/no/ok、三次上限保持 LAN v1。
        if not self._secret:
            self._send_plain(connection, {"t": "ok"})
            return protocol.derive_key("")
        nonce = os.urandom(16).hex()
        self._send_plain(connection, {"t": "challenge", "nonce": nonce})
        for _ in range(3):
            self.context.check_cancelled()
            msg = self._recv_plain(connection)
            mac = msg.get("mac", "") if isinstance(msg, dict) else None
            if (
                not isinstance(msg, dict) or msg.get("t") != "proof"
                or not isinstance(mac, str) or not mac.isascii()
                or not hmac.compare_digest(mac, protocol.proof(self._secret, nonce))
            ):
                self._send_plain(connection, {"t": "no"})
                continue
            self._send_plain(connection, {"t": "ok"})
            return protocol.derive_key(self._secret)
        return None

    def _wait_confirmed(self, confirmed):
        # 未发 device_info 的命令仍受 60s 审批门禁，取消会唤醒该等待。
        deadline = time.monotonic() + _DEVICE_CONFIRM_TIMEOUT
        while not self._stop.is_set():
            self.context.check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if confirmed.wait(min(0.1, remaining)):
                return True
        return False

    def _session_loop(
        self, connection, key, confirmed, authorized, session_id, address
    ):
        # 每个写命令在授权检查后、执行前检查重放缓存。
        while self._running and not self._stop.is_set():
            self.context.check_cancelled()
            msg, frame_id = self._recv_frame_with_identity(connection, key)
            if msg is None:
                break
            if type(msg) is not dict or "cmd" not in msg:
                continue
            cmd = msg["cmd"]
            if cmd == "device_info":
                result = self._cmd_device_info(
                    msg, confirmed, authorized, session_id, address
                )
            elif not isinstance(cmd, str):
                result = {"ok": False, "error": "未知命令"}
            elif not confirmed.is_set() and not self._wait_confirmed(confirmed):
                result = {"ok": False, "error": "设备未确认"}
            elif not authorized.is_set():
                result = {"ok": False, "error": "设备未授权"}
            elif self._is_replayed_mutation(cmd, frame_id, session_id):
                result = {"ok": False, "error": "重复请求"}
            else:
                result = self._commands.dispatch(msg)
            if self._stop.is_set():
                break
            self._send_frame(connection, key, result)

    def _cmd_device_info(self, msg, confirmed, authorized, session_id, address):
        # 原生审批由通用 dialog.confirm 返回，iframe 没有独立批准入口。
        if confirmed.is_set():
            if not authorized.is_set():
                return {"ok": False, "error": "设备未授权"}
            return {
                "ok": True, "approved": True,
                "allow_secret_config": self.allow_secret_config,
            }
        device = {}
        for field, default in (
            ("name", "未知设备"), ("model", ""), ("os", ""), ("ver", "")
        ):
            value = msg.get(field, default)
            device[field] = value[:256] if isinstance(value, str) else default
        public = dict(device, addr=f"{address[0]}:{address[1]}")
        with self._lock:
            self._pending[session_id] = public
        self._publish()
        approved = False
        deadline = time.monotonic() + _DEVICE_CONFIRM_TIMEOUT
        try:
            result = self.context.call("dialog@1", "confirm", {
                "title": "允许 LAN 设备连接？",
                "message": "\n".join(
                    ["设备请求访问本机图库与可分享设置："]
                    + [f"{field}: {value}" for field, value in public.items()]
                ),
            }, timeout=_DEVICE_CONFIRM_TIMEOUT)
            self.context.check_cancelled()
            approved = (
                type(result) is dict and result.get("approved") is True
                and time.monotonic() < deadline
                and self._running and not self._stop.is_set()
            )
        except TaskCancelled:
            raise
        except Exception:
            approved = False
        finally:
            with self._lock:
                self._pending.pop(session_id, None)
            confirmed.set()
        if approved:
            authorized.set()
            with self._lock:
                self._approved[session_id] = dict(
                    public, connected_at=int(time.time())
                )
        self._publish()
        return {
            "ok": True, "approved": approved,
            "allow_secret_config": self.allow_secret_config,
        }

    def _is_replayed_mutation(self, cmd, frame_id, session_id, direction="inbound"):
        # 只拒绝重放的写命令，ping/读取不改变兼容行为。
        return (
            isinstance(cmd, str) and cmd in _STATE_MUTATING_COMMANDS
            and self._replay_cache.check_and_record(
                session_id, direction, frame_id, cmd
            )
        )

    def _recv_exact(self, connection, count):
        # 读取与取消都在插件内完成，不把64MiB数据转发到宿主RPC。
        buffer = bytearray()
        while len(buffer) < count:
            self.context.check_cancelled()
            chunk = connection.receive_bytes(count - len(buffer))
            if not chunk:
                raise OSError("连接关闭")
            buffer.extend(chunk)
        return bytes(buffer)

    def _send_plain(self, connection, obj):
        # 握手明文帧由插件编码。
        connection.send_bytes(protocol.encode_plain(obj))

    def _recv_plain(self, connection):
        # 明文读取仍经过 MAX_FRAME 门禁。
        return protocol.decode_plain(lambda size: self._recv_exact(connection, size))

    def _send_frame(self, connection, key, obj):
        # 手机 v1 密文只在插件 socket 上传输。
        connection.send_bytes(protocol.encode_frame(key, obj))

    def _recv_frame_with_identity(self, connection, key):
        # 身份摘要只在插件内用于重放检查。
        return protocol.decode_frame(
            lambda size: self._recv_exact(connection, size), key
        )
