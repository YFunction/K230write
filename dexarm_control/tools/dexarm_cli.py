#!/usr/bin/env python3
"""dexarm_cli —— DexArm 命令行控制工具。

支持两类用法：
1. 命名命令（高层接口）：
     python3 dexarm_cli.py --port /dev/ttyS2 firmware
     python3 dexarm_cli.py --port /dev/ttyS2 position
     python3 dexarm_cli.py --port /dev/ttyS2 home
     python3 dexarm_cli.py --port /dev/ttyS2 move --x 0 --y 250 --z 20 --f 600
     python3 dexarm_cli.py --port /dev/ttyS2 module-set pen
2. 原始 G-code：
     python3 dexarm_cli.py --port /dev/ttyS2 gcode "M115"
     python3 dexarm_cli.py --port /dev/ttyS2 gcode "G1 X0 Y300 Z0 F600"
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dexarm import (DexArm, DexArmError, TransportError, MODULE_PEN,
                    MODULE_LASER, MODULE_PUMP, MODULE_PRINTER, MODULE_ROTARY)

MODULES = {"pen": MODULE_PEN, "laser": MODULE_LASER, "pump": MODULE_PUMP,
           "printer": MODULE_PRINTER, "rotary": MODULE_ROTARY}


def _print_response(resp):
    for line in resp.lines:
        print(line)


def main(argv=None):
    ap = argparse.ArgumentParser(description="DexArm 命令行控制工具")
    ap.add_argument("--port", default="/dev/ttyS2")
    ap.add_argument("--baud", type=int, default=1000000)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("firmware", help="查询固件版本 (M2010)")
    sub.add_parser("hardware", help="查询硬件版本 (M2011)")
    sub.add_parser("marlin", help="查询 Marlin 信息 (M115)")
    sub.add_parser("position", help="查询当前坐标 (M114)")
    sub.add_parser("module", help="查询当前模块 (M888)")
    sub.add_parser("home", help="HOME (M1112) —— 会运动")
    sub.add_parser("sync", help="等待运动完成 (M400)")

    p_move = sub.add_parser("move", help="G1 直线移动")
    p_move.add_argument("--x", type=float)
    p_move.add_argument("--y", type=float)
    p_move.add_argument("--z", type=float)
    p_move.add_argument("--f", type=int, dest="feedrate")

    p_mod = sub.add_parser("module-set", help="设置模块 M888 Pn")
    p_mod.add_argument("type", choices=sorted(MODULES))

    p_laser = sub.add_parser("laser", help="激光")
    p_laser.add_argument("state", choices=["on", "off"])
    p_laser.add_argument("--power", type=int, default=10)

    p_pump = sub.add_parser("pump", help="气泵")
    p_pump.add_argument("state", choices=["in", "out", "neutral", "stop"])

    p_gcode = sub.add_parser("gcode", help="发送原始 G-code")
    p_gcode.add_argument("text")

    args = ap.parse_args(argv)

    arm = DexArm(args.port, baudrate=args.baud)
    try:
        arm.connect()
        c = args.cmd
        if c == "firmware":
            print(arm.get_firmware_version())
        elif c == "hardware":
            print(arm.get_hardware_version())
        elif c == "marlin":
            print(arm.get_marlin_info())
        elif c == "position":
            x, y, z, e = arm.get_position()
            print("X:%.2f Y:%.2f Z:%.2f E:%.2f" % (x, y, z, e))
        elif c == "module":
            print(arm.get_module())
        elif c == "home":
            _print_response(arm.home())
        elif c == "sync":
            _print_response(arm.sync())
        elif c == "move":
            _print_response(arm.move_to(x=args.x, y=args.y, z=args.z, feedrate=args.feedrate))
        elif c == "module-set":
            _print_response(arm.set_module(MODULES[args.type]))
        elif c == "laser":
            _print_response(arm.laser_on(args.power) if args.state == "on" else arm.laser_off())
        elif c == "pump":
            meth = {"in": arm.pump_in, "out": arm.pump_out,
                    "neutral": arm.pump_neutral, "stop": arm.pump_stop}[args.state]
            _print_response(meth())
        elif c == "gcode":
            _print_response(arm.send(args.text))
    except (TransportError, DexArmError, ValueError) as exc:
        print("控制失败：%s" % exc, file=sys.stderr)
        return 2
    finally:
        arm.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
