"""DexArm ASCII G-code 串口事务层。"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Response:
    command: str
    lines: List[str] = field(default_factory=list)
    ok: bool = False
    error: Optional[str] = None
    timed_out: bool = False

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def __bool__(self) -> bool:
        return self.ok and not self.timed_out and self.error is None


class TransportError(Exception):
    """串口不可用、短写或会话失去同步。"""


class TimeoutError_(TransportError):
    """等待设备应答超时；命令执行结果未知。"""


class CommandError(TransportError):
    """设备明确返回 Error、Unknown command 或 Resend。"""


_OK = re.compile(r"^ok(?:\s+(?:N-?\d+|P\d+|B\d+))*\s*$", re.IGNORECASE)
_BAD = re.compile(r"^(?:echo:\s*)?(?:unknown command\b|error\b|resend\s*:)", re.IGNORECASE)


class SerialTransport:
    """逐条发送命令并收集完整回复。

    发生错误、超时或原始发送后会话标记为失去同步。调用方必须关闭并重新
    连接，然后用只读命令核查状态；尤其不能自动重发运动命令。
    """

    def __init__(self, port: str, baudrate: int = 1000000,
                 timeout: float = 0.05, write_timeout: float = 2.0,
                 logger=None):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.write_timeout = write_timeout
        self.logger = logger
        self._ser = None
        self._rx = bytearray()
        self._lines = deque()
        self._desynced = False
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._interrupted = threading.Event()

    def _log(self, msg: str):
        if self.logger is not None:
            self.logger(msg)

    def open(self):
        with self._lock, self._write_lock:
            if self._ser is not None:
                if self.is_open and not self._desynced:
                    return self._ser
                raise TransportError("session unusable; close before reopening")
            import serial
            self._ser = serial.Serial(
                self.port, self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                xonxoff=False, rtscts=False, dsrdtr=False,
                timeout=self.timeout,
                write_timeout=self.write_timeout,
            )
            self._rx.clear()
            self._lines.clear()
            self._desynced = False
            self._log("open %s @ %d 8N1" % (self.port, self.baudrate))
            return self._ser

    def close(self):
        with self._lock, self._write_lock:
            try:
                if self._ser is not None:
                    self._ser.close()
            finally:
                self._ser = None
                self._rx.clear()
                self._lines.clear()
                self._desynced = False
                self._interrupted.clear()

    @property
    def is_open(self) -> bool:
        return self._ser is not None and self._ser.is_open

    def drain(self, duration: float = 0.1):
        """仅在新建连接后清除旧输入；事务之间不得调用。"""
        with self._lock:
            if not self.is_open:
                raise TransportError("serial port not open")
            self._ser.reset_input_buffer()
            self._rx.clear()
            self._lines.clear()
            if duration > 0:
                time.sleep(duration)
                self._ser.reset_input_buffer()

    def _feed(self, data: bytes):
        for byte in data:
            if byte in (10, 13):
                if self._rx:
                    self._lines.append(self._rx.decode("utf-8", "replace"))
                    self._rx.clear()
            else:
                self._rx.append(byte)
                if len(self._rx) > 8192:
                    self._desynced = True
                    raise TransportError("response line exceeds 8192 bytes")

    def _read_line(self, deadline: float) -> Optional[str]:
        while time.monotonic() < deadline:
            if self._interrupted.is_set():
                raise TransportError("motion interrupted; reconnect and query position")
            if self._lines:
                return self._lines.popleft()
            # G-code acknowledgements are short, newline-terminated messages.
            # read(256) waits for the full buffer or the 50 ms serial timeout,
            # even when an "ok\r\n" already arrived; during dense G-code that
            # inserts a pause after every move and can starve the Marlin planner.
            chunk = self._ser.readline()
            if chunk:
                self._feed(chunk)
        return self._lines.popleft() if self._lines else None

    def _ensure_ready(self):
        if not self.is_open:
            raise TransportError("serial port not open")
        if self._desynced or self._interrupted.is_set():
            raise TransportError("session out of sync; close and reconnect, then query state")

    def request_quickstop(self) -> bool:
        """Send M410 on the existing port, even while a transaction awaits an ACK."""
        with self._write_lock:
            if not self.is_open or self._interrupted.is_set():
                return False
            self._interrupted.set()
            payload = b"M410\r\n"
            if self._ser.write(payload) != len(payload):
                raise TransportError("incomplete M410 write")
            self._log("TX: M410 (out-of-band, unconfirmed)")
            return True

    def transact(self, command: str, timeout_s: float = 5.0) -> Response:
        with self._lock:
            self._ensure_ready()
            if not isinstance(command, str) or not command.strip() or "\n" in command or "\r" in command:
                raise ValueError("command must be one nonempty line without CR/LF")
            if timeout_s <= 0:
                raise ValueError("timeout_s must be positive")
            try:
                encoded = command.encode("ascii")
            except UnicodeEncodeError as exc:
                raise ValueError("G-code command must be ASCII") from exc
            if len(encoded) > 90:
                raise ValueError("G-code command exceeds the 90-byte safety limit")

            payload = encoded + b"\r\n"
            response = Response(command=command)
            try:
                with self._write_lock:
                    self._ensure_ready()
                    self._log("TX: %s" % command)
                    written = self._ser.write(payload)
                    if written != len(payload):
                        self._desynced = True
                        raise TransportError("short write: %d/%d bytes" % (written, len(payload)))
                    self._ser.flush()
                deadline = time.monotonic() + timeout_s
                while True:
                    line = self._read_line(deadline)
                    if line is None:
                        response.timed_out = True
                        self._desynced = True
                        partial = self._rx.decode("utf-8", "replace")[:160]
                        self._log("TIMEOUT: no final ok; partial_bytes=%d partial=%r" %
                                  (len(self._rx), partial))
                        raise TimeoutError_(
                            "no final ok within %.1fs for %r; received: %s; partial_bytes=%d partial=%r" %
                            (timeout_s, command, response.text[:500], len(self._rx), partial))
                    response.lines.append(line)
                    self._log("RX: %s" % line)
                    if _BAD.match(line.strip()):
                        response.error = line
                        self._desynced = True
                        raise CommandError("%s -> %s" % (command, line))
                    if _OK.fullmatch(line.strip()):
                        response.ok = True
                        return response
            except (TransportError, ValueError):
                raise
            except Exception as exc:
                self._desynced = True
                raise TransportError("serial I/O failed during %r: %s" % (command, exc)) from exc

    def send_raw(self, data: bytes):
        """发送紧急或特殊字节后失去事务同步；只供显式恢复流程使用。"""
        with self._lock, self._write_lock:
            if not self.is_open:
                raise TransportError("serial port not open")
            self._desynced = True
            written = self._ser.write(data)
            self._ser.flush()
            if written != len(data):
                raise TransportError("short raw write: %d/%d bytes" % (written, len(data)))

    def read_line(self, timeout_s: float = 2.0) -> Optional[str]:
        """读取一行；主要用于连接诊断，不要与事务读取同时调用。"""
        with self._lock:
            if not self.is_open:
                raise TransportError("serial port not open")
            if timeout_s <= 0:
                raise ValueError("timeout_s must be positive")
            return self._read_line(time.monotonic() + timeout_s)
