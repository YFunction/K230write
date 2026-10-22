"""交互式手动控制所用的工作高度与运动逻辑。"""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Optional, Tuple

from .arm import DexArm


class ManualControlError(Exception):
    """手动操作前置条件不满足。"""


def _finite(value, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ManualControlError("%s must be a number" % name) from exc
    if not math.isfinite(result):
        raise ManualControlError("%s must be finite" % name)
    return result


class ManualController:
    """以设备坐标操作 X/Y；将用户设定的工作 Z 映射为设备 Z。

    不向固件发送 G92，因此设备原有 XYZ 坐标仍可供诊断。工作高度零点
    只在本进程设定或显式加载后生效；配置文件不会在启动时自动激活。
    """

    def __init__(self, arm: DexArm, profile_path,
                 feedrate: float = 600.0, step_mm: float = 1.0):
        self.arm = arm
        self.profile_path = Path(profile_path).expanduser()
        self.feedrate = self._positive(feedrate, "feedrate")
        self.step_mm = self._positive(step_mm, "step")
        self.work_zero_device_z: Optional[float] = None

    @staticmethod
    def _positive(value, name: str) -> float:
        result = _finite(value, name)
        if result <= 0:
            raise ManualControlError("%s must be positive" % name)
        return result

    def prepare(self):
        """只设置单位和坐标模式；不会自动回 HOME。"""
        self.arm.set_units_mm()
        self.arm.set_absolute()

    def position(self) -> Tuple[float, float, float, float]:
        # M114 can return a bare "ok" while a queued move finishes. Use the
        # shared read-only retry path, which never repeats a motion command.
        from .gcode_loader import read_position

        self.arm.sync(timeout_s=120.0)
        return read_position(self.arm)

    def work_z(self, device_z: float) -> Optional[float]:
        if self.work_zero_device_z is None:
            return None
        return device_z - self.work_zero_device_z

    def set_feedrate(self, value):
        self.feedrate = self._positive(value, "feedrate")

    def set_step(self, value):
        self.step_mm = self._positive(value, "step")

    def jog(self, axis: str, delta) -> Tuple[float, float, float, float]:
        axis = axis.lower()
        if axis not in ("x", "y", "z"):
            raise ManualControlError("jog axis must be x, y or z")
        change = _finite(delta, "jog distance")
        if change == 0:
            raise ManualControlError("jog distance must not be zero")
        if abs(change) > 20:
            raise ManualControlError("one jog is limited to 20 mm; repeat for longer moves")
        current = self.position()
        target = current["xyze".index(axis)] + change
        self.arm.move_to(**{axis: target, "feedrate": self.feedrate})
        return self.position()

    def axis_to(self, axis: str, value) -> Tuple[float, float, float, float]:
        axis = axis.lower()
        if axis not in ("x", "y", "z"):
            raise ManualControlError("axis must be x, y or z")
        target = _finite(value, "target")
        if axis == "z":
            if self.work_zero_device_z is None:
                raise ManualControlError("set zero-z or load-zero before using work Z")
            target += self.work_zero_device_z
        self.arm.sync(timeout_s=120.0)
        self.arm.move_to(**{axis: target, "feedrate": self.feedrate})
        return self.position()

    def goto(self, x, y, work_z) -> Tuple[float, float, float, float]:
        if self.work_zero_device_z is None:
            raise ManualControlError("set zero-z or load-zero before using work Z")
        target = {
            "x": _finite(x, "X"),
            "y": _finite(y, "Y"),
            "z": self.work_zero_device_z + _finite(work_z, "work Z"),
            "feedrate": self.feedrate,
        }
        self.arm.sync(timeout_s=120.0)
        self.arm.move_to(**target)
        return self.position()

    def _identity(self):
        return {
            "port": self.arm.transport.port,
            "baudrate": self.arm.transport.baudrate,
            "firmware": self.arm.get_firmware_version(),
            "hardware": self.arm.get_hardware_version(),
        }

    def _write_profile(self, profile):
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".work_height_", dir=str(self.profile_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(profile, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, self.profile_path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

    def zero_at_current(self) -> float:
        device_z = self.position()[2]
        profile = {"schema": 1, "device_zero_z_mm": device_z, **self._identity()}
        self._write_profile(profile)
        self.work_zero_device_z = device_z
        return device_z

    def saved_zero(self) -> Optional[float]:
        if not self.profile_path.exists():
            return None
        profile = self._read_profile()
        return profile["device_zero_z_mm"]

    def _read_profile(self):
        with self.profile_path.open("r", encoding="utf-8") as handle:
            profile = json.load(handle)
        if not isinstance(profile, dict) or profile.get("schema") != 1:
            raise ManualControlError("unsupported work-height profile")
        profile["device_zero_z_mm"] = _finite(profile.get("device_zero_z_mm"), "saved zero")
        return profile

    def load_zero(self) -> float:
        """显式激活已保存零点；要求端口、固件和硬件版本匹配。"""
        profile = self._read_profile()
        identity = self._identity()
        for key, expected in identity.items():
            if profile.get(key) != expected:
                raise ManualControlError("saved work height has different %s; set zero-z again" % key)
        self.position()
        self.work_zero_device_z = profile["device_zero_z_mm"]
        return self.work_zero_device_z

    def clear_zero(self):
        self.work_zero_device_z = None
        if self.profile_path.exists():
            self.profile_path.unlink()

    def home(self):
        """HOME 后停用软件工作零点，需重新核对工作平面。"""
        self.arm.home(timeout_s=120.0)
        self.arm.sync(timeout_s=120.0)
        self.work_zero_device_z = None
        return self.arm.get_position()
