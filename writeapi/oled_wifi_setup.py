"""Offline-only USB keyboard form displayed by the existing OLED menu."""
from queue import Empty, Queue
import threading
import time

from usb_keyboard import Keyboard, find_keyboard
from wifi_provision import WifiError, join_network, lan_ipv4, linked, wifi_status


class WifiSetup:
    def __init__(self):
        self.keyboard = None
        self.offline = False
        self.next_probe = 0.0
        self.dismissed = False
        self.stage = "ssid"
        self.ssid = ""
        self.entry = ""
        self.notice = ""
        self.result_until = 0.0
        self.address = None
        self.cancel = None
        self.worker = None

    def close(self):
        if self.cancel is not None:
            self.cancel.set()
        if self.keyboard is not None:
            self.keyboard.close()
            self.keyboard = None
        self.entry = ""
        self.ssid = ""
        self.stage = "ssid"

    def dismiss(self):
        self.dismissed = True
        self.close()

    def _show_ip(self, address, now):
        self.address = address
        self.stage = "connected"
        self.offline = False
        self.result_until = now + 30.0

    def _probe(self, now, force):
        self.next_probe = now + 3.0
        try:
            status = wifi_status()
        except WifiError:
            self.offline = False
            return
        self.offline = not linked(status)
        if not self.offline:
            self.dismissed = False
            if force:
                self._show_ip(lan_ipv4(status), now)
            elif self.stage == "connected":
                self.address = lan_ipv4(status)
            elif self.keyboard:
                self.close()
            return
        if self.stage == "connected":
            self.close()
        if self.keyboard or (self.worker and self.worker.is_alive()):
            return
        path = find_keyboard()
        if path is None:
            self.dismissed = False
        elif force or not self.dismissed:
            try:
                self.keyboard = Keyboard(path)
            except OSError:
                return
            self.stage = "ssid"
            self.notice = ""

    def _join(self):
        self.stage = "joining"
        self.cancel = threading.Event()
        self.results = Queue()
        ssid, password = self.ssid, self.entry
        self.entry = ""
        self.worker = threading.Thread(
            target=self._connect, args=(ssid, password, self.cancel, self.results),
            daemon=True,
        )
        self.worker.start()

    @staticmethod
    def _connect(ssid, password, cancel, results):
        try:
            address = join_network(ssid, password, cancel)
        except WifiError as exc:
            results.put((None, str(exc)))
        except OSError:
            results.put((None, "Wi-Fi 服务不可用"))
        else:
            results.put((address, None))

    def _input(self, action):
        if action in ("ESC", "INTERRUPT") or (self.stage == "connected" and action == "ENTER"):
            self.dismiss()
        elif self.stage in {"ssid", "password"}:
            if action == "ENTER":
                if self.stage == "ssid" and self.entry:
                    self.ssid, self.entry = self.entry, ""
                    self.stage = "password"
                elif self.stage == "password":
                    self._join()
            elif action == "BACKSPACE":
                self.entry = self.entry[:-1]
            elif action.startswith("CHAR:"):
                limit = 32 if self.stage == "ssid" else 64
                self.entry = (self.entry + action[5:])[:limit]

    def poll(self, now=None, force=False):
        """Return up to four OLED rows, or None to keep the task menu visible."""
        now = time.monotonic() if now is None else now
        if (force or now >= self.next_probe) and self.stage != "joining":
            self._probe(now, force)
        if not self.keyboard and self.stage != "connected":
            return None
        if self.stage == "joining":
            try:
                address, error = self.results.get_nowait()
            except Empty:
                pass
            else:
                if error is None:
                    self._show_ip(address, now)
                else:
                    self.stage = "password"
                    self.notice = error
        if self.stage == "connected" and now >= self.result_until:
            self.offline = False
            self.close()
            return None
        try:
            for action in self.keyboard.read_actions() if self.keyboard else ():
                self._input(action)
                if self.keyboard is None:
                    return None
        except OSError:
            self.dismissed = False
            self.close()
            return None
        if self.stage == "joining":
            return "正在连接 Wi-Fi", self.ssid, "请等待地址分配", "Esc 取消"
        if self.stage == "connected":
            return "Wi-Fi 已连接", "局域网 IP", self.address or "地址待分配", "K4 或回车返回"
        if self.stage == "password":
            prompt = "*" * min(len(self.entry), 13)
            return self.notice or "输入 Wi-Fi 密码", self.ssid, ">" + prompt + "_", "回车连接 Esc退"
        return "Wi-Fi 未连接", "输入网络名 SSID", ">" + self.entry[-13:] + "_", "回车下一步 Esc"
