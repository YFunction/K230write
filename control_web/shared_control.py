"""Cross-process UART ownership for the K230 keypad and web controller."""

from __future__ import annotations

from contextlib import contextmanager
try:
    import fcntl
except ImportError:
    fcntl = None
import json
import os
from pathlib import Path
import time

ROOT = Path("/run/lock")
ARM_LOCK = ROOT / "hexbot-arm.lock"
KEYPAD_LOCK = ROOT / "hexbot-keypad-priority.lock"
STATE = ROOT / "hexbot-arm-state.json"


def _open_lock(path):
    return os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)


def _locked(path):
    if fcntl is None:
        return False
    fd = _open_lock(path)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(fd)


def snapshot():
    if fcntl is None:
        return {"epoch": 0, "last_owner": None, "owner": None, "keypad_pending": False}
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {"epoch": 0, "last_owner": None, "owner": None}
    state["keypad_pending"] = _locked(KEYPAD_LOCK)
    if not _locked(ARM_LOCK):
        state["owner"] = None
    return state


def _record(owner, epoch):
    temp = STATE.with_name(f"{STATE.name}.{os.getpid()}.tmp")
    try:
        temp.write_text(json.dumps({"epoch": epoch, "last_owner": owner,
                                    "owner": owner}), encoding="utf-8")
        os.replace(temp, STATE)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def claim_web():
    if fcntl is None:
        yield
        return
    priority = _open_lock(KEYPAD_LOCK)
    arm = _open_lock(ARM_LOCK)
    held = False
    try:
        try:
            fcntl.flock(priority, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(arm, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("实体按键正在使用机械臂，请稍后再试。") from exc
        held = True
        _record("web", snapshot()["epoch"] + 1)
        fcntl.flock(priority, fcntl.LOCK_UN)
        yield
    finally:
        if held:
            fcntl.flock(arm, fcntl.LOCK_UN)
        os.close(arm)
        os.close(priority)


@contextmanager
def claim_keypad():
    priority = _open_lock(KEYPAD_LOCK)
    arm = _open_lock(ARM_LOCK)
    try:
        fcntl.flock(priority, fcntl.LOCK_EX)
        while True:
            try:
                fcntl.flock(arm, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.1)
        _record("keypad", snapshot()["epoch"] + 1)
        yield
    finally:
        os.close(arm)
        os.close(priority)


def keypad_requested():
    return _locked(KEYPAD_LOCK)
