import json
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

MAX_FRAME_BYTES = 16 * 1024 * 1024
HEADER_LIMIT = 256


class RpcError(RuntimeError):
    # 保留跨进程错误类别和结构化详情。
    def __init__(self, code, message, data=None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.data = data


class ChannelClosed(RpcError):
    # 表示传输已经关闭。
    def __init__(self, reason="channel closed"):
        super().__init__("channel_closed", str(reason))


class RpcTimeout(RpcError):
    # 表示单次调用超时，不取消远端任务。
    def __init__(self, method, timeout):
        super().__init__("timeout", f"{method}: no response in {timeout}s")


# 编码与宿主 Content-Length 通道兼容的帧。
def encode_frame(message):
    body = json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(body) > MAX_FRAME_BYTES:
        raise RpcError("protocol_error", "frame too large")
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


# 有界读取完整帧，允许底层流分段返回。
def read_frame(stream):
    header = stream.readline(HEADER_LIMIT + 1)
    if not header:
        return None
    name, separator, value = header.partition(b":")
    if (
        len(header) > HEADER_LIMIT
        or not separator
        or name.strip().lower() != b"content-length"
    ):
        raise RpcError("protocol_error", "invalid frame header")
    try:
        size = int(value.strip())
    except ValueError:
        raise RpcError("protocol_error", "invalid frame length") from None
    if not 0 <= size <= MAX_FRAME_BYTES:
        raise RpcError("protocol_error", "frame too large")
    if stream.readline(3) not in (b"\r\n", b"\n"):
        raise RpcError("protocol_error", "invalid frame separator")
    chunks = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            raise RpcError("protocol_error", "unexpected end of stream")
        chunks.append(chunk)
        remaining -= len(chunk)
    try:
        message = json.loads(b"".join(chunks).decode("utf-8"))
    except (ValueError, UnicodeError):
        raise RpcError("protocol_error", "invalid JSON frame") from None
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise RpcError("protocol_error", "invalid RPC envelope")
    return message


class RpcChannel:
    # 双向请求使用独立读线程，控制请求不与业务请求争抢线程。
    def __init__(
        self,
        reader,
        writer,
        on_request=None,
        on_notification=None,
        on_close=None,
        name="sdk-rpc",
        max_workers=8,
        on_request_complete=None,
    ):
        self._reader = reader
        self._writer = writer
        self._on_request = on_request
        self._on_notification = on_notification
        self._on_close = on_close
        self._on_request_complete = on_request_complete
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending = {}
        self._sequence = 0
        self._closed = False
        self._reason = ""
        self._requests = ThreadPoolExecutor(max_workers, thread_name_prefix=name)
        self._controls = ThreadPoolExecutor(1, thread_name_prefix=name + "-control")
        self._thread = threading.Thread(target=self._read_loop, daemon=True, name=name)

    # 启动唯一读线程。
    def start(self):
        self._thread.start()

    # 查询关闭状态。
    def is_closed(self):
        with self._lock:
            return self._closed

    # 发送请求并等待响应；关闭与注册等待槽使用同一把锁。
    def call(self, method, params=None, timeout=30.0):
        with self._lock:
            if self._closed:
                raise ChannelClosed(self._reason)
            self._sequence += 1
            request_id = self._sequence
            slot = {"event": threading.Event(), "error": None, "result": None}
            self._pending[request_id] = slot
        try:
            self._send({"jsonrpc": "2.0", "id": request_id, "method": method,
                        "params": params or {}})
            if not slot["event"].wait(timeout):
                raise RpcTimeout(method, timeout)
            if slot["error"] is not None:
                raise slot["error"]
            return slot["result"]
        finally:
            with self._lock:
                self._pending.pop(request_id, None)

    # 通知采用同一帧写锁。
    def notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    # 关闭通道并释放全部等待者。
    def close(self, reason="channel closed"):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._reason = str(reason)
            pending, self._pending = self._pending, {}
        for slot in pending.values():
            slot["error"] = ChannelClosed(reason)
            slot["event"].set()
        self._requests.shutdown(wait=False, cancel_futures=True)
        self._controls.shutdown(wait=False, cancel_futures=True)
        if self._on_close is not None:
            self._on_close(str(reason))

    # 完整写入一帧，写失败同时唤醒调用方。
    def _send(self, message):
        data = encode_frame(message)
        try:
            with self._write_lock:
                if self.is_closed():
                    raise ChannelClosed(self._reason)
                remaining = memoryview(data)
                while remaining:
                    written = self._writer.write(remaining)
                    if not written:
                        raise OSError("short RPC pipe write")
                    remaining = remaining[written:]
                self._writer.flush()
        except (OSError, ValueError) as error:
            self.close(str(error))
            raise ChannelClosed(str(error)) from error

    # 分派响应、请求与轻量通知。
    def _read_loop(self):
        reason = "eof"
        try:
            while not self.is_closed():
                message = read_frame(self._reader)
                if message is None:
                    break
                if "method" in message:
                    if "id" in message:
                        executor = (
                            self._controls if message["method"] in
                            ("task.cancel", "runtime.shutdown") else self._requests
                        )
                        executor.submit(self._handle, message)
                    elif self._on_notification is not None:
                        self._requests.submit(
                            self._on_notification, message["method"],
                            message.get("params") or {},
                        )
                else:
                    with self._lock:
                        slot = self._pending.pop(message.get("id"), None)
                    if slot is not None:
                        error = message.get("error")
                        if isinstance(error, dict):
                            slot["error"] = RpcError(
                                error.get("code"), error.get("message", ""),
                                error.get("data"),
                            )
                        else:
                            slot["result"] = message.get("result")
                        slot["event"].set()
        except Exception as error:
            reason = f"{type(error).__name__}: {error}"
        finally:
            self.close(reason)

    # 执行入站请求并返回结构化结果。
    def _handle(self, message):
        response = {"jsonrpc": "2.0", "id": message["id"]}
        try:
            if self._on_request is None:
                raise RpcError(-32601, "no request handler")
            response["result"] = self._on_request(
                message["method"], message.get("params") or {}
            )
            encode_frame(response)
        except RpcError as error:
            response = {"jsonrpc": "2.0", "id": message["id"], "error": {
                "code": error.code, "message": error.message, "data": error.data}}
        except Exception as error:
            # 回溯只写 stderr 供现场排错；协议响应不回传异常内容。
            traceback.print_exception(
                type(error), error, error.__traceback__, file=sys.stderr
            )
            response = {"jsonrpc": "2.0", "id": message["id"], "error": {
                "code": -32603, "message": "request failed"}}
        try:
            self._send(response)
            if self._on_request_complete is not None:
                self._on_request_complete(message["method"])
        except ChannelClosed:
            pass
