"""DexArm 高层控制接口。

基于 :mod:`dexarm.transport` 的串口事务层，把 DexArm 的 G-code 指令封装成
类型安全、带语义的方法。所有运动方法在返回前仅保证"命令已被设备确认（ok）"；
需要等待机械臂到位时，调用 :meth:`DexArm.sync`（发送 M400）。

参考：官方 API/SDK 与公开固件 Marlin_For_DexArm（提交 4bc99b5），
实测设备 Firmware V2.4.4 / Hardware V3.2 / Marlin 2.0.5.4。
"""

from __future__ import annotations

import math
import re
from typing import Optional, Tuple

from .transport import SerialTransport, Response, CommandError

# 末端模块类型（对应固件 M888 Pn 的 P 值）
MODULE_PEN = 0       # 笔架
MODULE_LASER = 1     # 激光
MODULE_PUMP = 2      # 气动（吸盘/软爪）
MODULE_PRINTER = 3   # 3D 打印
MODULE_ROTARY = 6    # 旋转模块（固件源码为 P6，注意官方旧文档写 P4）

# 坐标系 / 单位
MODE_ABSOLUTE = "G90"
MODE_RELATIVE = "G91"
UNITS_MM = "G21"
UNITS_INCH = "G20"


class DexArmError(Exception):
    """DexArm 高层错误。"""


def _parse_xyz(resp: Response) -> Tuple[float, float, float, float]:
    """从 M114 优先读取实际电机坐标，兼容只返回单行的固件。"""
    real_lines = [line for line in resp.lines
                  if line.lstrip().startswith("Real position ")]
    for line in reversed(real_lines if real_lines else resp.lines):
        values = re.findall(r"\b([XYZE]):\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))", line)
        by_axis = {axis: float(value) for axis, value in values}
        if all(axis in by_axis for axis in "XYZE"):
            position = tuple(by_axis[axis] for axis in "XYZE")
            if all(math.isfinite(value) for value in position):
                return position
    raise DexArmError("M114 reply contains no complete XYZE position: %r" % resp.text)


class DexArm:
    """DexArm 机械臂控制器。

    用法::

        arm = DexArm("/dev/ttyS2", baudrate=1000000)
        arm.connect()
        print(arm.get_firmware_version())
        arm.home()
        arm.move_to(x=0, y=250, z=20, feedrate=600)
        arm.sync()
        arm.close()
    """

    def __init__(self, port: str, baudrate: int = 1000000,
                 logger=None, default_timeout: float = 5.0):
        self.transport = SerialTransport(port, baudrate=baudrate, logger=logger)
        self.default_timeout = default_timeout

    # ---------- 连接 ----------
    def connect(self):
        self.transport.open()
        self.transport.drain(0.1)
        return self

    def close(self):
        self.transport.close()

    @property
    def is_connected(self) -> bool:
        return self.transport.is_open

    def __enter__(self):
        return self.connect()

    def __exit__(self, *exc):
        self.close()

    # ---------- 底层：发送任意 G-code ----------
    def send(self, command: str, timeout_s: Optional[float] = None) -> Response:
        """发送任意 G-code 并等待 ``ok``，返回完整响应。"""
        return self.transport.transact(
            command, self.default_timeout if timeout_s is None else timeout_s)

    # ---------- 信息查询（只读，安全） ----------
    def get_firmware_version(self) -> str:
        """M2010：DexArm 固件版本。"""
        resp = self.send("M2010")
        for line in resp.lines:
            if re.search(r"\bfirmware\b", line, re.IGNORECASE):
                return line.strip()
        raise DexArmError("M2010 reply contains no firmware version: %r" % resp.text)

    def get_hardware_version(self) -> str:
        """M2011：DexArm 硬件版本。"""
        resp = self.send("M2011")
        for line in resp.lines:
            if re.search(r"\bhardware\b", line, re.IGNORECASE):
                return line.strip()
        raise DexArmError("M2011 reply contains no hardware version: %r" % resp.text)

    def get_marlin_info(self) -> str:
        """M115：Marlin 固件信息（多行）。"""
        resp = self.send("M115")
        return resp.text

    def get_position(self) -> Tuple[float, float, float, float]:
        """M114：当前坐标，返回 (x, y, z, e)。"""
        resp = self.send("M114")
        return _parse_xyz(resp)

    def get_module(self) -> str:
        """M888（无参数）：查询当前末端模块类型。"""
        resp = self.send("M888")
        for line in resp.lines:
            low = line.lower()
            for name in ("pen", "laser", "pump", "3d", "rotary", "camera", "custom"):
                if name in low:
                    return name
        raise DexArmError("M888 was acknowledged but module identity was not returned on this port")

    # ---------- 坐标 / 单位 ----------
    def set_absolute(self):
        """G90：绝对坐标模式。"""
        self.send("G90")

    def set_relative(self):
        """G91：相对坐标模式。"""
        self.send("G91")

    def set_units_mm(self):
        """G21：毫米单位。"""
        self.send("G21")

    def set_units_inch(self):
        """G20：英寸单位。"""
        self.send("G20")

    def set_work_origin(self):
        """G92 X0 Y0 Z0 E0：把当前位置设为工作原点。"""
        self.send("G92 X0 Y0 Z0 E0")

    # ---------- 运动 ----------
    def _move(self, mode: str, x=None, y=None, z=None, e=None,
              feedrate: Optional[int] = None, timeout_s: Optional[float] = None):
        cmd = mode
        if feedrate is not None:
            if not math.isfinite(feedrate) or feedrate <= 0:
                raise ValueError("feedrate must be a positive finite number in mm/min")
            cmd += " F%s" % format(feedrate, ".3f").rstrip("0").rstrip(".")
        for axis, v in (("X", x), ("Y", y), ("Z", z), ("E", e)):
            if v is not None:
                if not math.isfinite(v):
                    raise ValueError("%s must be finite" % axis)
                cmd += " %s%.3f" % (axis, v)
        if cmd == mode:
            raise ValueError("move requires at least one coordinate or feedrate")
        return self.send(cmd, timeout_s=timeout_s)

    def move_to(self, x=None, y=None, z=None, e=None,
                feedrate: Optional[int] = None, timeout_s: Optional[float] = None) -> Response:
        """G1：直线插补移动到目标坐标（绝对/相对取决于当前模式）。"""
        return self._move("G1", x, y, z, e, feedrate, timeout_s)

    def fast_move_to(self, x=None, y=None, z=None, e=None,
                     feedrate: Optional[int] = None, timeout_s: Optional[float] = None) -> Response:
        """G0：快速移动（模式受 M2000/M2001 影响）。"""
        return self._move("G0", x, y, z, e, feedrate, timeout_s)

    def move_relative(self, dx=0.0, dy=0.0, dz=0.0, feedrate: Optional[int] = None) -> Response:
        """以相对模式移动（先切 G91 再 G1，结束后切回 G90）。"""
        self.set_relative()
        result = self.move_to(x=dx, y=dy, z=dz, feedrate=feedrate)
        self.set_absolute()
        return result

    def home(self, timeout_s: float = 60.0) -> Response:
        """M1112：回到 HOME（X0 Y300 Z0）。会运动，需净空。"""
        return self.send("M1112", timeout_s=timeout_s)

    def recalibrate(self, timeout_s: float = 60.0) -> Response:
        """M1111：移到重校准姿态。会运动。"""
        return self.send("M1111", timeout_s=timeout_s)

    def sync(self, timeout_s: float = 60.0) -> Response:
        """M400：等待此前排队的运动全部完成。"""
        return self.send("M400", timeout_s=timeout_s)

    def quickstop(self) -> Response:
        """M410：快速停止当前运动。"""
        return self.send("M410")

    def dwell_ms(self, ms: int) -> Response:
        """G4 P：暂停 ms 毫秒。"""
        return self.send("G4 P%d" % ms)

    def dwell_s(self, seconds: int) -> Response:
        """G4 S：暂停 seconds 秒。"""
        return self.send("G4 S%d" % seconds)

    def set_g0_mode(self, linear: bool) -> Response:
        """切换 G0 模式：linear=True -> M2000（线性），False -> M2001（快速）。"""
        return self.send("M2000" if linear else "M2001")

    # ---------- 末端模块 ----------
    def set_module(self, module: int) -> Response:
        """M888 Pn：设置末端模块类型（会写配置）。"""
        if module not in (MODULE_PEN, MODULE_LASER, MODULE_PUMP,
                          MODULE_PRINTER, MODULE_ROTARY):
            raise ValueError("unsupported module; use 0, 1, 2, 3 or 6 for this firmware")
        return self.send("M888 P%d" % module)

    # ---------- 气泵 / 吸盘 / 软爪 ----------
    def pump_in(self) -> Response:
        """M1000：气泵进气（吸盘吸取 / 软爪张开，二者相反）。"""
        return self.send("M1000")

    def pump_out(self) -> Response:
        """M1001：气泵排气（吸盘释放 / 软爪闭合）。"""
        return self.send("M1001")

    def pump_neutral(self) -> Response:
        """M1002：复位到中性/释放气压。"""
        return self.send("M1002")

    def pump_stop(self) -> Response:
        """M1003：停止气泵动作。"""
        return self.send("M1003")

    # ---------- 激光 ----------
    def laser_on(self, power: int = 10) -> Response:
        """M3 S：打开激光，power 为占空比 0-255（S1 为极低功率描边）。"""
        if not isinstance(power, int) or not 0 <= power <= 255:
            raise ValueError("laser power must be an integer from 0 to 255")
        return self.send("M3 S%d" % power)

    def laser_off(self) -> Response:
        """M5：关闭激光。"""
        return self.send("M5")

    # ---------- 传送带 ----------
    def conveyor(self, speed_mm_per_min: int, direction: int) -> Response:
        """M2012 F D：传送带运行（D0 顺时针，D1 逆时针，F 单位 mm/min）。"""
        if not isinstance(speed_mm_per_min, int) or speed_mm_per_min <= 0:
            raise ValueError("conveyor speed must be a positive integer in mm/min")
        if direction not in (0, 1):
            raise ValueError("conveyor direction must be 0 or 1")
        return self.send("M2012 F%d D%d" % (speed_mm_per_min, direction))

    def conveyor_stop(self) -> Response:
        """M2013：停止传送带。"""
        return self.send("M2013")

    # ---------- 旋转模块 ----------
    def rotary_init(self) -> Response:
        """M2100：初始化旋转模块。"""
        return self.send("M2100")

    def rotary_angle(self) -> Response:
        """M2101（无参数）：查询旋转模块角度。"""
        return self.send("M2101")

    def rotary_to(self, absolute_angle: int) -> Response:
        """M2101 Pn：旋转模块转到绝对角度 n（0-360）。"""
        if not isinstance(absolute_angle, int) or not 0 <= absolute_angle <= 360:
            raise ValueError("rotary absolute angle must be an integer from 0 to 360")
        return self.send("M2101 P%d" % absolute_angle)

    def rotary_relative(self, delta: int) -> Response:
        """M2101 Rn：旋转模块相对旋转 n 度。"""
        if not isinstance(delta, int):
            raise ValueError("rotary relative angle must be an integer")
        return self.send("M2101 R%d" % delta)

    # ---------- 便捷流程 ----------
    def initialize(self, timeout_s: float = 60.0):
        """初始化流程：单位毫米 + 绝对坐标 + HOME + 同步。会运动。"""
        self.set_units_mm()
        self.set_absolute()
        self.home(timeout_s=timeout_s)
        self.sync(timeout_s=timeout_s)

    def go_xy_plane(self, z: float, feedrate: Optional[int] = None) -> Response:
        """把 Z 轴抬/降到指定高度（仅改 Z）。"""
        return self.move_to(z=z, feedrate=feedrate)
