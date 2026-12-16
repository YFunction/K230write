"""Join and remember a WPA2-Personal network from the K230 local console."""
from contextlib import contextmanager
import hashlib
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import socket
import tempfile
import time

CONTROL_SOCKET = "/run/wpa_supplicant/wlan0"
LOCK = Path("/run/lock/hexbot-wifi.lock")
PROFILE = Path("/etc/hexbot-wifi.json")
PROFILE_TAG = '"hexbot-keyboard"'


class WifiError(RuntimeError):
    """An operator-facing error that must never contain credentials."""


class ProvisioningBusy(WifiError):
    """Another process is selecting a network."""


@contextmanager
def wifi_lock():
    import fcntl

    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProvisioningBusy("Wi-Fi 正在切换") from None
        yield
    finally:
        os.close(fd)


class WpaControl:
    """Talk to the local supplicant without secrets in child process arguments."""
    def __enter__(self):
        self.directory = tempfile.TemporaryDirectory(prefix="hexbot-wpa-", dir="/run")
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            self.socket.settimeout(1.0)
            self.socket.bind(str(Path(self.directory.name) / "control"))
            self.socket.connect(CONTROL_SOCKET)
        except OSError:
            self.__exit__(None, None, None)
            raise WifiError("Wi-Fi 服务暂不可用") from None
        return self

    def __exit__(self, *_):
        self.socket.close()
        self.directory.cleanup()

    def request(self, command):
        try:
            self.socket.send(command.encode("ascii"))
            return self.socket.recv(65536).decode("utf-8", "replace").strip()
        except OSError:
            raise WifiError("Wi-Fi 服务未响应") from None

    def expect_ok(self, command):
        if self.request(command) != "OK":
            raise WifiError("Wi-Fi 服务拒绝设置")

    def status(self):
        return dict(line.split("=", 1) for line in self.request("STATUS").splitlines() if "=" in line)

    def networks(self):
        for line in self.request("LIST_NETWORKS").splitlines()[1:]:
            fields = line.split("\t")
            if len(fields) >= 4 and fields[0].isdigit():
                yield fields[0], fields[3]


def linked(status):
    return status.get("wpa_state") == "COMPLETED"


def lan_ipv4(status):
    try:
        return str(IPv4Address(status.get("ip_address", "")))
    except ValueError:
        return None


def wifi_status():
    with WpaControl() as control:
        return control.status()


def make_profile(ssid, password):
    encoded = ssid.encode("utf-8")
    if not 1 <= len(encoded) <= 32 or any(ord(char) < 32 or ord(char) == 127 for char in ssid):
        raise WifiError("SSID 需 1–32 字节")
    if re.fullmatch(r"[0-9a-fA-F]{64}", password):
        psk = password.lower()
    elif re.fullmatch(r"[ -~]{8,63}", password):
        psk = hashlib.pbkdf2_hmac("sha1", password.encode("ascii"), encoded, 4096, 32).hex()
    else:
        raise WifiError("密码需 8–63 字符")
    return {"ssid": ssid, "psk": psk}


def remember_profile(profile):
    fd, path = tempfile.mkstemp(prefix=".hexbot-wifi-", dir=PROFILE.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(profile, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(path, PROFILE)
    finally:
        Path(path).unlink(missing_ok=True)


def add_profile(control, profile):
    network = control.request("ADD_NETWORK")
    if not network.isdigit():
        raise WifiError("无法创建 Wi-Fi 配置")
    try:
        for key, value in (
            ("ssid", profile["ssid"].encode("utf-8").hex()),
            ("key_mgmt", "WPA-PSK"),
            ("psk", profile["psk"]),
            ("scan_ssid", "1"),
            ("id_str", PROFILE_TAG),
        ):
            control.expect_ok(f"SET_NETWORK {network} {key} {value}")
    except WifiError:
        _restore(control, network)
        raise
    return network


def _restore(control, network, previous=()):
    commands = [f"REMOVE_NETWORK {network}", *(f"ENABLE_NETWORK {old}" for old in previous)]
    if previous:
        commands.append("REASSOCIATE")
    for command in commands:
        try:
            control.expect_ok(command)
        except WifiError:
            # The manager can retry known profiles when the control socket returns.
            continue


def ensure_saved_profile():
    """Load the last local network after netplan recreates the supplicant."""
    if not PROFILE.is_file():
        return None
    try:
        profile = json.loads(PROFILE.read_text(encoding="utf-8"))
        if not re.fullmatch(r"[0-9a-f]{64}", profile["psk"]):
            raise ValueError("invalid PSK")
        profile = make_profile(profile["ssid"], profile["psk"])
    except (KeyError, TypeError, ValueError, OSError, WifiError):
        raise WifiError("已保存的 Wi-Fi 配置无效") from None
    with WpaControl() as control:
        for network, _ in control.networks():
            if control.request(f"GET_NETWORK {network} id_str") == PROFILE_TAG:
                if control.request(f"GET_NETWORK {network} ssid") in (
                        profile["ssid"].encode("utf-8").hex(), json.dumps(profile["ssid"], ensure_ascii=False)):
                    return profile["ssid"], network
        return profile["ssid"], add_profile(control, profile)


def join_network(ssid, password, cancel, wait_seconds=40):
    profile = make_profile(ssid, password)
    with wifi_lock(), WpaControl() as control:
        before = control.status()
        if linked(before):
            raise WifiError("Wi-Fi 已恢复")
        existing = list(control.networks())
        previous = [network for network, flags in existing if "DISABLED" not in flags]
        if cancel.is_set():
            raise WifiError("已取消")
        network = add_profile(control, profile)
        selected = False
        try:
            if linked(control.status()):
                raise WifiError("Wi-Fi 已恢复")
            if cancel.is_set():
                raise WifiError("已取消")
            selected = True
            control.expect_ok(f"SELECT_NETWORK {network}")
            deadline = time.monotonic() + wait_seconds
            while time.monotonic() < deadline:
                if cancel.is_set():
                    raise WifiError("已取消")
                status = control.status()
                address = lan_ipv4(status)
                if status.get("id") == network and linked(status) and address:
                    try:
                        remember_profile(profile)
                    except OSError:
                        raise WifiError("无法保存 Wi-Fi 配置") from None
                    break
                cancel.wait(0.5)
            else:
                raise WifiError("连接超时，请重试")
        except WifiError:
            _restore(control, network, previous if selected else ())
            raise
        for old, _ in existing:
            try:
                if control.request(f"GET_NETWORK {old} id_str") == PROFILE_TAG:
                    control.expect_ok(f"REMOVE_NETWORK {old}")
            except WifiError:
                break
        return address
