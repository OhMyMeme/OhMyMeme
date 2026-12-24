"""局域网互联 - UDP 发现 + TCP 加密会话服务（手机 App 与电脑配对）"""

import base64
import hashlib
import hmac
import io
import json
import logging
import os
import platform
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    HAS_AESGCM = True
except ImportError:
    HAS_AESGCM = False

from . import __version__
from .config import (
    _SECRET_KEYS,
    get_config,
    import_limits,
)
from .database import get_db
from .manifest import build as build_manifest

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
MAX_FRAME = 64 * 1024 * 1024  # 帧上限 64MB
MAX_FILE_SIZE = 64 * 1024 * 1024  # 单文件大小上限 64MB
_HANDSHAKE_TIMEOUT = 10  # 握手超时（秒）
_IDLE_TIMEOUT = 60  # 会话空闲超时（秒）
_DEVICE_CONFIRM_TIMEOUT = 60  # 设备确认超时（秒）
_IV_LEN = 12
_TAG_LEN = 16

# 服务器运行状态（供设置页轮询）
_lan_state = {
    "status": "stopped",  # stopped | running | error
    "port": 0,
    "start_time": 0,
    "clients": [],  # 已连接设备列表
    "last_error": "",
    "allow_secret_config": False,  # 允许密钥传输（仅内存生效）
    # 发现诊断：区分「广播没到（防火墙/端口）」与「回了但手机没收（接口）」
    "discover_count": 0,
    "last_discover_at": 0,
    "last_discover_from": "",
    "last_reply_at": 0,
    "last_reply_error": "",
    "iface_mode": "",  # pktinfo | sendto
    # 互联开关与绑定模式：LAN 开→绑 0.0.0.0 带 UDP 发现；仅 USB→绑 127.0.0.1
    "lan_on": False,
    "usb_on": False,
    "iface": "",  # 当前 TCP 绑定地址（运行中有效）
}
_lan_lock = threading.Lock()
_server = None
_server_cfg = {"port": 17852, "secret": ""}
_confirm_cb = None  # 设备连接确认回调，由 WebUI 注入（阻塞等待用户决定）
_DEVICES_FILENAME = "lan_devices.json"  # 已配对设备记录（data_dir 下，跨重启保留）
_DEVICES_MAX = 50

# 手机↔电脑传输进度（供设置页轮询，样式对齐云端 _sync_state）
_transfer_lock = threading.Lock()
_transfer_state = {
    "active": False,
    "direction": "",  # send | receive（电脑视角：发送到手机 / 接收手机数据）
    "current_file": "",
    "files_done": 0,
    "files_total": 0,
    "bytes_done": 0,
    "bytes_total": 0,
    "start_time": 0.0,
    "updated": 0.0,
}
_TRANSFER_IDLE = 5  # 秒，超过无更新视为传输结束

# USB 互联状态：adb 端口转发管理（手机经 USB 连 127.0.0.1 复用同一 TCP 服务）
_usb_lock = threading.Lock()
_usb_mgr_lock = threading.Lock()
_usb_state = {
    "enabled": False,
    "adb_ok": False,
    "adb_error": "",
    "devices": [],  # [{serial, model, state, forwarded}]
    "last_poll": 0,
}
_usb_thread = None
_usb_stop_evt = None
_usb_active = ""  # 当前持有端口转发的设备 serial
_USB_POLL_INTERVAL = 3  # 秒


def _devices_path() -> Path:
    return Path(get_config().data_dir) / _DEVICES_FILENAME


def load_devices() -> list:
    """读取已配对设备列表（文件缺失/损坏时返回空列表）"""
    try:
        data = json.loads(_devices_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict) and d.get("ip")]


def _save_devices(devices: list):
    """原子写已配对设备列表，失败仅告警"""
    path = _devices_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps(devices, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, path)
    except OSError as e:
        logger.warning(f"save lan devices failed: {e}")


def record_device(ip: str, device: dict) -> list:
    """记录一台已确认设备（按 IP 去重，更新名称/系统与最近配对时间）"""
    ip = (ip or "").strip()
    if not ip:
        return load_devices()
    now = int(time.time())
    devices = load_devices()
    entry = next((d for d in devices if d.get("ip") == ip), None)
    if entry is None:
        entry = {"ip": ip, "first_seen": now}
        devices.append(entry)
    entry.update(
        {
            "name": str(device.get("name") or "未知设备"),
            "model": str(device.get("model") or ""),
            "os": str(device.get("os") or ""),
            "ver": str(device.get("ver") or ""),
            "last_seen": now,
        }
    )
    devices.sort(key=lambda d: int(d.get("last_seen") or 0), reverse=True)
    devices = devices[:_DEVICES_MAX]
    _save_devices(devices)
    return devices


def _devices_snapshot() -> list:
    """已配对设备 + 当前在线标记（clients 里的 addr 形如 ip:port）"""
    online = {str(c.get("addr", "")).split(":")[0] for c in _lan_state["clients"]}
    devices = load_devices()
    for d in devices:
        d["online"] = d.get("ip") in online
    return devices


def _transfer_update(direction, current_file, nbytes, meta=None):
    """记录一次文件/配置传输（done 为本端实际收发量，total 取手机 meta 声明值）"""
    now = time.time()
    with _transfer_lock:
        st = _transfer_state
        if (
            not st["active"]
            or now - st["updated"] > _TRANSFER_IDLE
            or (st["files_total"] > 0 and st["files_done"] >= st["files_total"])
        ):
            st["active"] = True
            st["direction"] = direction
            st["files_done"] = 0
            st["bytes_done"] = 0
            st["files_total"] = 0
            st["bytes_total"] = 0
            st["start_time"] = now
        st["direction"] = direction
        st["current_file"] = current_file
        st["files_done"] += 1
        st["bytes_done"] += int(nbytes)
        if isinstance(meta, dict):
            ft = meta.get("files_total")
            bt = meta.get("bytes_total")
            if isinstance(ft, int) and ft >= 0:
                st["files_total"] = ft
            if isinstance(bt, int) and bt >= 0:
                st["bytes_total"] = bt
        st["updated"] = now


def _transfer_snapshot():
    """返回传输进度快照；空闲超时或全部完成时 active=False"""
    now = time.time()
    with _transfer_lock:
        st = dict(_transfer_state)
    if st["active"]:
        if now - st["updated"] > _TRANSFER_IDLE:
            st["active"] = False
        elif st["files_total"] > 0 and st["files_done"] >= st["files_total"]:
            st["active"] = False
    return st


class LanServer:
    """UDP 发现 + TCP 加密会话服务（单实例）"""

    def __init__(self):
        self._lock = threading.Lock()
        self._running = False
        self._udp_sock = None
        self._tcp_sock = None
        self._threads = []
        self._port = 0
        self._secret = ""
        self._iface = "0.0.0.0"
        self._discover = True
        self._clients = {}
        self._udp_pktinfo = False
        self._tls = threading.local()

    # --- 生命周期 ---

    def start(
        self, port: int, secret: str, iface: str = "0.0.0.0", discover: bool = True
    ) -> bool:
        if not HAS_AESGCM:
            with _lan_lock:
                _lan_state["status"] = "error"
                _lan_state["last_error"] = "缺少 cryptography 依赖"
            return False
        with self._lock:
            if self._running:
                return False
            self._running = True
        self._port = int(port)
        self._secret = secret or ""
        self._iface = iface
        self._discover = discover
        ok = True
        try:
            if discover:
                self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                self._udp_sock.bind((iface, self._port))
                self._udp_sock.settimeout(0.5)
                self._udp_pktinfo = False
                try:
                    self._udp_sock.setsockopt(socket.IPPROTO_IP, socket.IP_PKTINFO, 1)
                    self._udp_pktinfo = True
                except (AttributeError, OSError):
                    pass
            self._tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._tcp_sock.bind((iface, self._port))
            self._tcp_sock.listen(8)
            self._tcp_sock.settimeout(0.5)
        except OSError as e:
            self._cleanup_sockets()
            logger.error("LAN 端口 %s 无法监听: %s", self._port, e)
            with _lan_lock:
                _lan_state["status"] = "error"
                _lan_state["last_error"] = f"端口 {self._port} 无法监听: {e}"
            with self._lock:
                self._running = False
            return False
        # 发现计数先清零再起线程：否则启动瞬间收到的广播会被随后的清零点抹掉
        with _lan_lock:
            _lan_state["discover_count"] = 0
            _lan_state["last_discover_at"] = 0
            _lan_state["last_discover_from"] = ""
            _lan_state["last_reply_at"] = 0
            _lan_state["last_reply_error"] = ""
            if discover:
                _lan_state["iface_mode"] = "pktinfo" if self._udp_pktinfo else "sendto"
            else:
                _lan_state["iface_mode"] = ""
        if discover:
            self._spawn_thread(self._udp_loop)
        self._spawn_thread(self._tcp_loop)
        with _lan_lock:
            _lan_state["status"] = "running"
            _lan_state["port"] = self._port
            _lan_state["start_time"] = int(time.time())
            _lan_state["last_error"] = ""
            _lan_state["iface"] = iface
        logger.info(f"LAN 服务已启动，端口 {self._port}（绑定 {iface}）")
        return ok

    def is_running(self):
        """服务是否仍存活（UDP 发现线程异常退出后会置 False）"""
        with self._lock:
            return self._running

    def stop(self):
        with self._lock:
            running = self._running
            self._running = False
        # socket 与线程无条件收尾：UDP 线程出错退出时 _running 已为假，但从「清运行态」
        # 到「关 socket」之间有窗口，跳过清理会让随后替换的新实例绑不上端口
        self._cleanup_sockets()
        for t in self._threads:
            t.join(timeout=1)
        self._threads.clear()
        # 状态无条件收敛：UDP 线程异常退出后 _running 已为假，若此时直接返回，
        # 用户关掉开关后设置页会一直显示 error，已连接设备也留在列表里
        with _lan_lock:
            _lan_state["status"] = "stopped"
            _lan_state["port"] = 0
            _lan_state["start_time"] = 0
            _lan_state["clients"] = []
            _lan_state["iface"] = ""
        if running:
            logger.info("LAN 服务已停止")

    def _cleanup_sockets(self):
        for s in (self._udp_sock, self._tcp_sock):
            if s:
                try:
                    s.close()
                except OSError:
                    pass
        self._udp_sock = None
        self._tcp_sock = None

    def _spawn_thread(self, target):
        t = threading.Thread(target=target, daemon=True)
        t.start()
        self._threads.append(t)

    # --- UDP 发现 ---

    def _udp_loop(self):
        errors = 0
        while self._running:
            try:
                if self._udp_pktinfo:
                    data, ancdata, _, addr = self._udp_sock.recvmsg(2048, 256)
                else:
                    data, addr = self._udp_sock.recvfrom(2048)
                    ancdata = []
            except socket.timeout:
                continue
            except (AttributeError, NotImplementedError):
                # recvmsg 不可用的平台：禁 pktinfo 退化 recvfrom，继续发现
                self._udp_pktinfo = False
                with _lan_lock:
                    _lan_state["iface_mode"] = "sendto"
                continue
            except OSError as e:
                # 单次错误（如 Windows 的 WSAECONNRESET）不能终止发现线程，
                # 否则服务显示 running 而手机永远扫不到
                errors += 1
                if errors <= 3:
                    logger.warning("LAN UDP 接收错误: %s", e)
                if errors > 20:
                    logger.error("LAN UDP 发现线程连续错误过多，已停止")
                    # 先写 error 再清运行态：反序时模块级 start() 可能已经建了
                    # 新实例并把状态写成 running，旧线程随后又把 error 盖回去
                    with _lan_lock:
                        _lan_state["status"] = "error"
                        _lan_state["last_error"] = f"UDP 接收失败: {e}"
                    with self._lock:
                        self._running = False
                    self._cleanup_sockets()
                    break
                time.sleep(0.2)
                continue
            errors = 0
            try:
                msg = json.loads(data.decode("utf-8", errors="replace"))
            except Exception:
                continue
            if not isinstance(msg, dict) or msg.get("t") != "discover":
                continue
            count = 0
            with _lan_lock:
                _lan_state["discover_count"] += 1
                count = _lan_state["discover_count"]
                _lan_state["last_discover_at"] = int(time.time())
                _lan_state["last_discover_from"] = "%s:%s" % (addr[0], addr[1])
            if count <= 5:
                logger.info("LAN 收到设备发现请求: %s:%s", addr[0], addr[1])
            else:
                logger.debug("LAN 收到设备发现请求: %s:%s", addr[0], addr[1])
            reply = {
                "t": "hello",
                "name": platform.node(),
                "os": platform.system(),
                "ver": __version__,
                "need_secret": bool(self._secret),
            }
            payload = json.dumps(reply, ensure_ascii=False).encode("utf-8")
            src_addr = self._extract_pktinfo_src(ancdata)
            try:
                self._send_udp_reply(payload, addr, src_addr)
                with _lan_lock:
                    _lan_state["last_reply_at"] = int(time.time())
                    _lan_state["last_reply_error"] = ""
            except OSError as e:
                logger.warning("LAN 回包失败 %s:%s: %s", addr[0], addr[1], e)
                with _lan_lock:
                    _lan_state["last_reply_error"] = str(e)

    def _extract_pktinfo_src(self, ancdata):
        """提取广播到达的本地接口（Linux 返回 ("ip", ip)；Windows ("ifindex", n)）"""
        for level, ctype, cdata in ancdata:
            if level != socket.IPPROTO_IP or ctype != socket.IP_PKTINFO:
                continue
            try:
                if sys.platform == "win32":
                    # Windows in_pktinfo 仅 8 字节 (ipi_addr, ipi_ifindex)，无
                    # spec_dst；ipi_addr 是目的地址（广播），只有接口索引可用
                    _, ifindex = struct.unpack("4sI", cdata)
                    if not ifindex:
                        return None
                    return ("ifindex", ifindex)
                else:
                    _, spec_dst, _ = struct.unpack("i4s4s", cdata)
                    return ("ip", socket.inet_ntoa(spec_dst))
            except (struct.error, OSError):
                return None
        return None

    def _send_udp_reply(self, data, addr, src):
        """UDP 回包：可固定源接口则 sendmsg（多网卡/虚拟网卡环境保证回包走真实网卡）"""
        if self._udp_pktinfo and src:
            try:
                kind, val = src
                pinfo = None
                if sys.platform == "win32" and kind == "ifindex":
                    src_ip = self._win_ifindex_source_ip(val, addr)
                    if src_ip:
                        # Windows 发送时 ipi_addr 为源地址，ipi_ifindex 指定出口
                        pinfo = struct.pack("4sI", socket.inet_aton(src_ip), val)
                elif kind == "ip":
                    pinfo = struct.pack("i4s4s", 0, socket.inet_aton(val), b"\x00" * 4)
                if pinfo:
                    self._udp_sock.sendmsg(
                        [data],
                        [(socket.IPPROTO_IP, socket.IP_PKTINFO, pinfo)],
                        0,
                        addr,
                    )
                    return
            except (AttributeError, NotImplementedError, struct.error, OSError):
                logger.debug("LAN UDP 回包 sendmsg 失败，退化为 sendto")
        self._udp_sock.sendto(data, addr)

    def _win_ifindex_source_ip(self, ifindex, peer):
        """Windows：用 IP_UNICAST_IF 钉住接收接口，connect 后 getsockname 取该接口 IP"""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                opt = getattr(socket, "IP_UNICAST_IF", 31)
                # IP_UNICAST_IF 接口索引须为网络字节序（MSDN），勿用本机字节序
                s.setsockopt(socket.IPPROTO_IP, opt, struct.pack("!I", ifindex))
                s.connect((peer[0], peer[1]))
                return s.getsockname()[0]
            finally:
                s.close()
        except OSError:
            return None

    # --- TCP 会话 ---

    def _tcp_loop(self):
        while self._running:
            try:
                conn, addr = self._tcp_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self._spawn_thread(lambda c=conn, a=addr: self._handle_conn(c, a))

    def _handle_conn(self, conn, addr):
        try:
            conn.settimeout(_HANDSHAKE_TIMEOUT)
            key = self._handshake(conn)
            if not key:
                return
            conn.settimeout(_IDLE_TIMEOUT)
            # 设备信息不含对端地址，按线程记录会话来源（同设备换端口重连按 IP 归并）
            self._tls.peer_ip = str(addr[0])
            self._clients[addr] = time.time()
            self._sync_clients()
            confirmed = threading.Event()
            if _confirm_cb is None:
                # 无确认回调（测试/无 UI 环境）直接放行
                confirmed.set()
            try:
                self._session_loop(conn, key, confirmed)
            finally:
                self._clients.pop(addr, None)
                self._sync_clients()
        except (OSError, ValueError, json.JSONDecodeError) as e:
            logger.debug(f"LAN conn {addr}: {e}")
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _sync_clients(self):
        now = time.time()
        with _lan_lock:
            # 旧实例被替换后，它残留的连接在收尾时仍会走到这里；不校验所有权
            # 会用旧的 _clients 覆盖全局列表，把新实例已连接的设备抹掉
            if _server is not self:
                return
            _lan_state["clients"] = [
                {"addr": f"{addr[0]}:{addr[1]}", "connected_at": int(t)}
                for addr, t in list(self._clients.items())
                if now - t < _IDLE_TIMEOUT
            ]

    # --- 握手 ---

    def _handshake(self, conn):
        if not self._secret:
            # 无密钥直接放行（本地信任网络）
            self._send_plain(conn, {"t": "ok"})
            return _derive_key("")
        nonce = os.urandom(16).hex()
        self._send_plain(conn, {"t": "challenge", "nonce": nonce})
        for attempt in range(3):
            msg = self._recv_plain(conn)
            if not isinstance(msg, dict) or msg.get("t") != "proof":
                self._send_plain(conn, {"t": "no"})
                continue
            expected = hmac.new(
                self._secret.encode(), nonce.encode(), hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(msg.get("mac", ""), expected):
                self._send_plain(conn, {"t": "no"})
                continue
            self._send_plain(conn, {"t": "ok"})
            return _derive_key(self._secret)
        return None

    # --- 会话命令循环 ---

    def _session_loop(self, conn, key, confirmed: threading.Event):
        while self._running:
            msg = self._recv_frame(conn, key)
            if msg is None:
                break
            if not isinstance(msg, dict) or "cmd" not in msg:
                continue
            cmd = msg.get("cmd")
            if cmd == "device_info":
                result = self._cmd_device_info(msg, confirmed)
            elif not confirmed.is_set():
                # 未确认设备前挂起其他命令
                if not confirmed.wait(timeout=_DEVICE_CONFIRM_TIMEOUT):
                    result = {"ok": False, "error": "设备未确认"}
                else:
                    result = self._dispatch(msg)
            else:
                result = self._dispatch(msg)
            if isinstance(result, dict):
                self._send_frame(conn, key, result)

    def _cmd_device_info(self, msg: dict, confirmed: threading.Event) -> dict:
        """处理手机端设备描述，弹窗确认后返回批准结果"""
        device = {
            "name": msg.get("name", "未知设备"),
            "model": msg.get("model", ""),
            "os": msg.get("os", ""),
            "ver": msg.get("ver", ""),
        }
        entry = {"device": device, "approved": False, "done": threading.Event()}
        with _lan_lock:
            _lan_state["pending_confirm"] = entry
        try:
            cb = _confirm_cb
            if cb:
                try:
                    cb(device)
                except Exception:
                    logger.warning("device confirm callback error")
                entry["done"].wait(timeout=_DEVICE_CONFIRM_TIMEOUT)
            else:
                # 无确认回调（如测试/无 UI）默认放行
                entry["approved"] = True
            approved = bool(entry["approved"])
        finally:
            with _lan_lock:
                _lan_state.pop("pending_confirm", None)
        confirmed.set()
        if approved:
            # 记入互联设备列表（按 IP 去重，设置页可长期查看最近配对过的设备）
            record_device(getattr(self._tls, "peer_ip", ""), device)
        with _lan_lock:
            allow_secret = bool(_lan_state["allow_secret_config"])
        return {
            "ok": True,
            "approved": approved,
            "allow_secret_config": allow_secret,
        }

    def _dispatch(self, msg: dict) -> dict:
        cmd = msg.get("cmd")
        if cmd == "pull_manifest":
            return self._cmd_pull_manifest()
        if cmd == "push_manifest":
            return self._cmd_push_manifest(msg.get("manifest"))
        if cmd == "pull_file":
            return self._cmd_pull_file(msg)
        if cmd == "push_file":
            return self._cmd_push_file(msg)
        if cmd == "get_config":
            return self._cmd_get_config(msg)
        if cmd == "send_config":
            return self._cmd_send_config(msg)
        if cmd == "ping":
            return {"ok": True, "ver": __version__}
        return {"ok": False, "error": f"未知命令: {cmd}"}

    # --- 命令实现 ---

    def _cmd_pull_manifest(self) -> dict:
        from .manifest import load as load_manifest

        build_manifest()
        return {"ok": True, "manifest": load_manifest()}

    def _cmd_push_manifest(self, manifest) -> dict:
        if not isinstance(manifest, dict):
            return {"ok": False, "error": "manifest 格式错误"}
        from .sync import (
            _apply_remote_collections,
            _apply_remote_favorites,
            _apply_remote_names,
            _apply_remote_order,
            _apply_remote_tags,
        )

        db = get_db()
        try:
            _apply_remote_order(manifest)
            _apply_remote_collections(manifest, reconcile=True)
            _apply_remote_names(manifest)
            _apply_remote_tags(manifest)
            _apply_remote_favorites(manifest)
        except Exception as e:
            logger.warning(f"push_manifest apply error: {e}")
            # 失败前的写入已提交，重建本地清单保持与 DB 一致；但不能对手机回报成功，
            # 否则部分应用会被当成全部生效
            build_manifest()
            return {"ok": False, "error": f"应用清单失败: {e}", "applied": False}
        build_manifest()
        return {"ok": True, "local_count": db.count()}

    def _cmd_pull_file(self, msg: dict) -> dict:
        filename = msg.get("filename", "")
        meta = msg.get("meta")
        if not _safe_fname(filename):
            return {"ok": False, "error": "非法文件名"}
        path = _find_meme_file(filename)
        if not path:
            return {"ok": False, "error": "文件不存在"}
        try:
            data = Path(path).read_bytes()
        except OSError as e:
            return {"ok": False, "error": str(e)}
        _transfer_update("send", filename, len(data), meta)
        data_b64 = base64.b64encode(data).decode()
        return {"ok": True, "filename": filename, "data": data_b64}

    def _cmd_push_file(self, msg: dict) -> dict:
        filename = msg.get("filename", "")
        meta = msg.get("meta")
        if not _safe_fname(filename):
            return {"ok": False, "error": "非法文件名"}
        data_b64 = msg.get("data", "")
        if not data_b64:
            return {"ok": False, "error": "缺少文件数据"}
        try:
            data = base64.b64decode(data_b64)
        except Exception:
            return {"ok": False, "error": "文件数据解码失败"}
        if len(data) > MAX_FILE_SIZE:
            return {"ok": False, "error": "文件超过大小限制"}
        _transfer_update("receive", filename, len(data), meta)
        expected = msg.get("sha256")
        if expected and hmac.compare_digest(hashlib.sha256(data).hexdigest(), expected):
            pass  # sha256 校验通过
        elif expected:
            return {"ok": False, "error": "文件哈希不一致"}
        return _import_bytes(data, filename)

    def _cmd_get_config(self, msg: dict) -> dict:
        # 配置拉取：allow_secret_config 关闭时剔除密钥字段
        cfg = get_config()
        d = cfg.to_dict()
        d.pop("grid_zoom", None)
        with _lan_lock:
            allow_secret = bool(_lan_state["allow_secret_config"])
        if not allow_secret:
            for k in _SECRET_KEYS:
                d.pop(k, None)
        _transfer_update("send", "", 0, msg.get("meta"))
        return {"ok": True, "config": d}

    def _cmd_send_config(self, msg: dict) -> dict:
        # 配置推送：allow_secret_config 关闭时忽略密钥字段
        config = msg.get("config")
        if not isinstance(config, dict):
            return {"ok": False, "error": "配置格式错误"}
        cfg = get_config()
        with _lan_lock:
            allow_secret = bool(_lan_state["allow_secret_config"])
        config = {
            k: v
            for k, v in config.items()
            if k != "grid_zoom" and (allow_secret or k not in _SECRET_KEYS)
        }
        cfg.update_from_dict(config)
        cfg.save()
        _transfer_update("receive", "", 0, msg.get("meta"))
        return {"ok": True}

    # --- 帧协议 ---

    def _recv_exact(self, conn, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise OSError("连接关闭")
            buf += chunk
        return buf

    def _send_plain(self, conn, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        conn.sendall(struct.pack(">I", len(data)) + data)

    def _recv_plain(self, conn) -> dict:
        hdr = self._recv_exact(conn, 4)
        (ln,) = struct.unpack(">I", hdr)
        if ln > MAX_FRAME:
            raise ValueError("帧过大")
        payload = self._recv_exact(conn, ln)
        return json.loads(payload.decode("utf-8"))

    def _send_frame(self, conn, key: bytes, obj: dict):
        plain = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        iv = os.urandom(_IV_LEN)
        ct = AESGCM(key).encrypt(iv, plain, None)
        conn.sendall(struct.pack(">I", _IV_LEN + len(ct)) + iv + ct)

    def _recv_frame(self, conn, key: bytes) -> dict:
        hdr = self._recv_exact(conn, 4)
        (ln,) = struct.unpack(">I", hdr)
        if ln > MAX_FRAME or ln < _IV_LEN + _TAG_LEN:
            raise ValueError("帧长度非法")
        body = self._recv_exact(conn, ln)
        iv, ct = body[:_IV_LEN], body[_IV_LEN:]
        plain = AESGCM(key).decrypt(iv, ct, None)
        return json.loads(plain.decode("utf-8"))


def _derive_key(secret: str) -> bytes:
    """由共享密钥派生 AES-GCM 会话密钥"""
    if not secret:
        return b"\x00" * 32
    return hashlib.pbkdf2_hmac(
        "sha256", secret.encode(), b"ohmy-meme-lan", 100000, dklen=32
    )


def _safe_fname(name) -> bool:
    """校验文件名，拒绝路径穿越与绝对路径"""
    return (
        isinstance(name, str)
        and bool(name)
        and name not in (".", "..")
        and not name.startswith((".", "/", "\\", "~", ".."))
        and "/" not in name
        and "\\" not in name
    )


def _find_meme_file(filename: str):
    """在缓存目录递归查找表情文件"""
    cache_dir = get_config().cache_dir
    direct = cache_dir / filename
    if direct.exists() and direct.is_file():
        return direct
    for root, _, files in os.walk(cache_dir):
        if filename in files:
            full = os.path.join(root, filename)
            if os.path.isfile(full):
                return full
    return None


def _import_bytes(data: bytes, filename: str) -> dict:
    """把收到的文件字节校验合法性后按哈希去重入库（不合法不落盘，杜绝孤儿文件）"""
    db = get_db()
    cache_dir = get_config().cache_dir
    ext = _detect_ext(data[:16]) or os.path.splitext(filename)[1] or ".png"
    if not ext:
        return {"ok": False, "error": "无法识别的图片格式"}
    # 先解码校验图片，确认宽高有效后才写缓存，避免孤儿文件
    try:
        from PIL import Image as PILImage

        img = PILImage.open(io.BytesIO(data))
        w, h = img.size
    except Exception:
        return {"ok": False, "error": "图片解析失败"}
    if w <= 0 or h <= 0:
        return {"ok": False, "error": "图片尺寸无效"}
    max_bytes, max_px = import_limits()
    if max_bytes and len(data) > max_bytes:
        return {
            "ok": False,
            "error": "文件超过 %dMB 限制" % (max_bytes // (1024 * 1024)),
        }
    if max_px and max(w, h) > max_px:
        return {"ok": False, "error": "分辨率超过 %dK 限制" % (max_px // 1000)}
    fhash = hashlib.sha256(data).hexdigest()
    if db.get_by_hash(fhash):
        return {"ok": True, "dedup": True}
    dst = cache_dir / f"{fhash[:16]}{ext}"
    try:
        dst.write_bytes(data)
    except OSError:
        return {"ok": False, "error": "写入缓存失败"}
    db.add_meme(
        filename=dst.name,
        file_hash=fhash,
        width=w,
        height=h,
        file_size=len(data),
        mime_type=f"image/{ext[1:]}",
        original_name=os.path.splitext(filename)[0],
    )
    build_manifest()
    return {"ok": True, "filename": dst.name}


def _detect_ext(data: bytes):
    """按魔数识别图片扩展名，未知返回空串"""
    if data.startswith(b"\x89PNG"):
        return ".png"
    if data.startswith(b"\xff\xd8"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"BM"):
        return ".bmp"
    return ""


# --- 对外接口 ---


def start(port: int = 17852, secret: str = "") -> bool:
    """打开局域网互联开关（设置页开关调用），按双开关重算服务绑定"""
    with _lan_lock:
        _server_cfg["port"] = int(port)
        _server_cfg["secret"] = secret or ""
        _lan_state["lan_on"] = True
    return _recompute_server()


def stop_lan():
    """关闭局域网互联开关：USB 互联仍开启时服务保持 127.0.0.1 回环模式"""
    with _lan_lock:
        _lan_state["lan_on"] = False
    return _recompute_server()


def set_usb_enabled(on: bool, port: int = None, secret: str = None) -> bool:
    """开关 USB 互联：起停 adb 管理线程并按双开关重算服务绑定"""
    global _usb_thread, _usb_stop_evt
    on = bool(on)
    with _lan_lock:
        _lan_state["usb_on"] = on
        if port is not None:
            _server_cfg["port"] = int(port)
        if secret is not None:
            _server_cfg["secret"] = secret or ""
    if on:
        with _usb_lock:
            _usb_state["enabled"] = True
            _usb_state["adb_ok"] = False
            _usb_state["adb_error"] = ""
            _usb_state["devices"] = []
        # 先停旧管理线程再启新线程：重复开启时双轮询会各自持有转发决策
        old_evt = _usb_stop_evt
        if old_evt is not None:
            old_evt.set()
        _usb_stop_evt = threading.Event()
        t = threading.Thread(target=_usb_loop, args=(_usb_stop_evt,), daemon=True)
        _usb_thread = t
        t.start()
    else:
        _stop_usb()
    return _recompute_server()


def stop():
    """停止全部互联服务（恢复默认/程序退出时调用）"""
    with _lan_lock:
        _lan_state["lan_on"] = False
        _lan_state["usb_on"] = False
    _stop_usb()
    if _server is not None:
        _server.stop()


def _recompute_server() -> bool:
    """按 LAN/USB 双开关重算服务：均关则停服；LAN 开绑全网卡带发现，仅 USB 绑回环"""
    global _server
    with _lan_lock:
        lan_on = bool(_lan_state["lan_on"])
        usb_on = bool(_lan_state["usb_on"])
        port = int(_server_cfg["port"])
        secret = str(_server_cfg["secret"] or "")
    if not lan_on and not usb_on:
        if _server is not None:
            _server.stop()
        return True
    iface = "0.0.0.0" if lan_on else "127.0.0.1"
    discover = lan_on
    srv = _server
    if (
        srv is not None
        and srv.is_running()
        and (srv._iface, srv._port, srv._secret, srv._discover)
        == (iface, port, secret, discover)
    ):
        return True
    # 旧实例可能「对象还在、线程已退」：直接换实例会让旧 socket 与端口失去引用，
    # 只能先停掉再新建，否则再次启动会卡在端口占用或一直无人监听
    if srv is not None:
        srv.stop()
    _server = LanServer()
    return _server.start(port, secret, iface=iface, discover=discover)


# --- USB 互联（adb 端口转发管理） ---


def _usb_loop(evt):
    """USB 管理主循环：确保 adb 就绪后周期轮询在线设备并维护端口转发"""
    from . import adb_util

    adb_path = ""
    while not evt.is_set():
        try:
            if not adb_path:
                adb_path = adb_util.ensure_adb() or ""
                with _usb_lock:
                    _usb_state["adb_ok"] = bool(adb_path)
                    if not adb_path:
                        _usb_state["adb_error"] = "ADB 未就绪（正在自动下载或下载失败）"
            if adb_path:
                _usb_poll_once(adb_util, adb_path)
        except Exception as e:
            logger.warning("USB 互联管理异常: %s", e)
            with _usb_lock:
                _usb_state["adb_error"] = str(e)
        evt.wait(_USB_POLL_INTERVAL)
    logger.debug("USB 互联管理线程退出")


def _usb_poll_once(adb_util, adb_path):
    """单次轮询：解析在线设备，按需建立/切换 adb reverse 端口转发（与收尾共用管理锁）"""
    global _usb_active
    with _usb_mgr_lock:
        with _lan_lock:
            port = int(_server_cfg["port"])
        spec = "tcp:%d" % port
        try:
            r = adb_util._run_adb(adb_path, ["devices", "-l"], timeout=15)
        except subprocess.TimeoutExpired:
            with _usb_lock:
                _usb_state["adb_error"] = "ADB 响应超时"
            return
        except Exception as e:
            with _usb_lock:
                _usb_state["adb_error"] = str(e)
            return
        if r.returncode != 0:
            err = (r.stderr or "").strip()[:200] or "ADB 返回错误"
            with _usb_lock:
                _usb_state["adb_error"] = err
            return
        devices = _usb_parse_devices(r.stdout or "")
        online = [d["serial"] for d in devices if d["state"] == "device"]
        with _usb_lock:
            active = _usb_active
        target = active if active in online else (online[0] if online else "")
        has_entry = _usb_has_reverse(adb_util, adb_path, spec)
        if target:
            # reverse 条目按设备注册，已有条目（含上次 adb 服务重启后残留）即视为就绪
            if not has_entry:
                rr = _usb_add_reverse(adb_util, adb_path, target, spec)
                if rr != 0:
                    target = ""
        elif has_entry:
            # 无在线设备但条目还在（如设备刚断开），顺手清理
            try:
                adb_util._run_adb(adb_path, ["reverse", "--remove", spec], timeout=10)
            except Exception:
                pass
        if target != active:
            with _usb_lock:
                _usb_active = target
        with _usb_lock:
            _usb_state["adb_ok"] = True
            _usb_state["devices"] = [
                {
                    "serial": d["serial"],
                    "model": d["model"],
                    "state": d["state"],
                    "forwarded": d["state"] == "device" and d["serial"] == _usb_active,
                }
                for d in devices
            ]
            _usb_state["last_poll"] = int(time.time())
            _usb_state["adb_error"] = ""


def _usb_has_reverse(adb_util, adb_path, spec):
    """adb 当前是否已注册该端口的 reverse 转发条目"""
    try:
        r = adb_util._run_adb(adb_path, ["reverse", "--list"], timeout=10)
    except Exception:
        return False
    if r is None or r.returncode != 0:
        return False
    return bool(re.search(re.escape(spec) + r"(?!\d)", r.stdout or ""))


def _usb_add_reverse(adb_util, adb_path, serial, spec):
    """注册 reverse 转发（手机侧监听→电脑），失败先清残留监听再重试，返回 adb 返回值"""
    rr = None
    try:
        rr = adb_util._run_adb(
            adb_path, ["-s", serial, "reverse", spec, spec], timeout=10
        )
    except Exception:
        pass
    if rr is not None and rr.returncode == 0:
        return 0
    try:
        adb_util._run_adb(
            adb_path, ["-s", serial, "reverse", "--remove", spec], timeout=10
        )
        rr = adb_util._run_adb(
            adb_path, ["-s", serial, "reverse", spec, spec], timeout=10
        )
    except Exception:
        return 1
    return rr.returncode if rr is not None else 1


def _usb_parse_devices(output: str):
    """解析 `adb devices -l` 输出为 [{serial, model, state}]"""
    devices = []
    for line in (output or "").splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        if serial.startswith("*"):
            continue
        model = ""
        for p in parts[2:]:
            if p.startswith("model:"):
                model = p[len("model:") :].replace("_", " ")
                break
        devices.append({"serial": serial, "model": model, "state": state})
    return devices


def _usb_teardown():
    """清除 adb reverse 端口转发并复位 USB 状态（与轮询共用管理锁，防关后残留转发）"""
    global _usb_active
    from . import adb_util

    with _usb_mgr_lock:
        with _usb_lock:
            active = _usb_active
            _usb_active = ""
        if not active:
            return
        with _lan_lock:
            port = int(_server_cfg["port"])
        adb = adb_util.detect_adb()
        if adb:
            spec = "tcp:%d" % port
            try:
                adb_util._run_adb(
                    adb, ["-s", active, "reverse", "--remove", spec], timeout=10
                )
            except Exception:
                pass


def _stop_usb():
    """关闭 USB 互联：停管理线程、清端口转发并收敛状态"""
    with _usb_lock:
        _usb_state["enabled"] = False
        _usb_state["devices"] = []
        _usb_state["adb_error"] = ""
    if _usb_stop_evt is not None:
        _usb_stop_evt.set()
    _usb_teardown()


def _usb_snapshot() -> dict:
    """USB 互联状态快照（设置页轮询）"""
    with _usb_lock:
        return {
            "enabled": bool(_usb_state["enabled"]),
            "adb_ok": bool(_usb_state["adb_ok"]),
            "adb_error": _usb_state["adb_error"],
            "devices": [dict(d) for d in _usb_state["devices"]],
            "last_poll": _usb_state["last_poll"],
        }


def get_status() -> dict:
    """返回服务状态（设置页轮询），含传输进度、待确认设备与已配对设备列表"""
    devices = _devices_snapshot()
    usb = _usb_snapshot()
    with _lan_lock:
        pending = _lan_state.get("pending_confirm")
        clients = list(_lan_state["clients"])

        return {
            "status": _lan_state["status"],
            "port": _lan_state["port"],
            "start_time": _lan_state["start_time"],
            "clients": clients,
            "devices": devices,
            "lan_on": bool(_lan_state["lan_on"]),
            "usb_on": bool(_lan_state["usb_on"]),
            "iface": _lan_state["iface"],
            "usb": usb,
            "last_error": _lan_state["last_error"],
            "allow_secret_config": bool(_lan_state["allow_secret_config"]),
            "transfer": _transfer_snapshot(),
            "pending_confirm": dict(pending["device"]) if pending else None,
            "discover_count": _lan_state["discover_count"],
            "last_discover_at": _lan_state["last_discover_at"],
            "last_discover_from": _lan_state["last_discover_from"],
            "last_reply_at": _lan_state["last_reply_at"],
            "last_reply_error": _lan_state["last_reply_error"],
            "iface_mode": _lan_state["iface_mode"],
        }


def set_allow_secret_config(enabled: bool):
    """设置是否允许密钥传输（仅内存生效，不落盘）"""
    with _lan_lock:
        _lan_state["allow_secret_config"] = bool(enabled)


def set_confirm_callback(cb):
    """注入设备连接确认回调（由 WebUI 调用，接收设备信息 dict，返回是否批准）"""
    global _confirm_cb
    old = _confirm_cb
    _confirm_cb = cb
    return old


def confirm_device(approved: bool):
    """由 JS 弹窗回传设备批准结果（见 _LanConfirm 记录）"""
    entry = _lan_state.get("pending_confirm")
    if entry:
        with _lan_lock:
            entry["approved"] = bool(approved)
            entry["done"].set()


def runtime_secret():
    """当前运行中服务的互联密钥（未运行时返回 None）

    设置页开启服务时用输入框里的值启动（可能尚未保存），二维码必须用
    握手实际使用的密钥，否则手机扫码会因 challenge 不匹配被拒。
    """
    srv = _server
    if srv is None:
        return None
    return str(getattr(srv, "_secret", "") or "")


def get_lan_ip() -> str:
    """获取本机局域网 IP（用于设置页展示）"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"
