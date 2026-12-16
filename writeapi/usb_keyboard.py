"""Read a USB keyboard directly so Wi-Fi credentials stay off the system console."""

import os
from pathlib import Path
import re
import struct

EVIOCGRAB = 0x40044590

EVENT = struct.Struct("llHHi")
EV_KEY = 1
SHIFT_KEYS = {42, 54}
CTRL_KEYS = {29, 97}
CHAR_KEYS = {
    2: ("1", "!"), 3: ("2", "@"), 4: ("3", "#"), 5: ("4", "$"),
    6: ("5", "%"), 7: ("6", "^"), 8: ("7", "&"), 9: ("8", "*"),
    10: ("9", "("), 11: ("0", ")"), 12: ("-", "_"), 13: ("=", "+"),
    16: ("q", "Q"), 17: ("w", "W"), 18: ("e", "E"), 19: ("r", "R"),
    20: ("t", "T"), 21: ("y", "Y"), 22: ("u", "U"), 23: ("i", "I"),
    24: ("o", "O"), 25: ("p", "P"), 26: ("[", "{"), 27: ("]", "}"),
    30: ("a", "A"), 31: ("s", "S"), 32: ("d", "D"), 33: ("f", "F"),
    34: ("g", "G"), 35: ("h", "H"), 36: ("j", "J"), 37: ("k", "K"),
    38: ("l", "L"), 39: (";", ":"), 40: ("'", '"'), 41: ("`", "~"),
    43: ("\\", "|"), 44: ("z", "Z"), 45: ("x", "X"), 46: ("c", "C"),
    47: ("v", "V"), 48: ("b", "B"), 49: ("n", "N"), 50: ("m", "M"),
    51: (",", "<"), 52: (".", ">"), 53: ("/", "?"), 57: (" ", " "),
}


def find_keyboard():
    by_id = sorted(Path("/dev/input/by-id").glob("*-event-kbd"))
    try:
        devices = Path("/proc/bus/input/devices").read_text(encoding="utf-8")
    except OSError:
        devices = ""
    candidates = list(by_id)
    for block in devices.split("\n\n"):
        handlers = re.search(r"^H: Handlers=(.*)$", block, re.MULTILINE)
        if handlers and "kbd" in handlers.group(1).split():
            match = re.search(r"\bevent\d+\b", handlers.group(1))
            if match:
                candidates.append(Path("/dev/input") / match.group(0))
    for candidate in candidates:
        try:
            event = candidate.resolve(strict=True).name
            device = (Path("/sys/class/input") / event / "device").resolve(strict=True)
        except OSError:
            continue
        if any(re.fullmatch(r"usb\d+", part) for part in device.parts):
            return candidate
    return None


class Keyboard:
    def __init__(self, path):
        import fcntl

        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(self.fd, EVIOCGRAB, 1)
        except OSError:
            os.close(self.fd)
            raise
        self.pending = bytearray()
        self.shift = set()
        self.ctrl = set()
        self.caps = False

    def close(self):
        os.close(self.fd)

    def read_actions(self):
        try:
            chunk = os.read(self.fd, 4096)
        except BlockingIOError:
            return []
        if not chunk:
            raise OSError("USB keyboard disconnected")
        self.pending.extend(chunk)
        actions = []
        while len(self.pending) >= EVENT.size:
            _, _, event_type, code, value = EVENT.unpack_from(self.pending)
            del self.pending[:EVENT.size]
            if event_type != EV_KEY:
                continue
            if code in SHIFT_KEYS:
                (self.shift.add if value else self.shift.discard)(code)
                continue
            if code in CTRL_KEYS:
                (self.ctrl.add if value else self.ctrl.discard)(code)
                continue
            if value not in (1, 2):  # key down or auto-repeat
                continue
            if code == 58 and value == 1:  # Caps Lock
                self.caps = not self.caps
            elif code in (28, 96):
                actions.append("ENTER")
            elif code == 14:
                actions.append("BACKSPACE")
            elif code == 1:
                actions.append("ESC")
            elif code == 103:
                actions.append("UP")
            elif code == 108:
                actions.append("DOWN")
            elif code == 15:
                actions.append("CHAR:    ")
            elif self.ctrl and code == 46:
                actions.append("INTERRUPT")
            elif code in CHAR_KEYS and not self.ctrl:
                normal, shifted = CHAR_KEYS[code]
                use_shift = bool(self.shift)
                if normal.isalpha():
                    use_shift ^= self.caps
                actions.append("CHAR:" + (shifted if use_shift else normal))
        return actions
