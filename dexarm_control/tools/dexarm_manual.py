#!/usr/bin/env python3
"""DexArm 交互式手动控制台；设备坐标与用户工作 Z 同时显示。"""

import argparse
import os
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dexarm import DexArm, DexArmError, TransportError
from dexarm.manual import ManualController, ManualControlError
from dexarm.simulator import SimulatedArm


HELP = """命令：
  status                  查看设备 XYZ/E、工作 Z、速度和步长
  speed <mm/min>          设置后续手动移动速度，例如 speed 600
  step <mm>               设置快捷点动步长，例如 step 1
  jog <x|y|z> <+|-|mm>   点动；+/- 使用当前步长，例如 jog z -
  axis <x|y|z> <mm>      X/Y 为设备坐标；Z 为工作坐标
  goto <x> <y> <work-z>  移到指定 X/Y/工作 Z
  zero-z                  将当前位置设为工作 Z=0，并保存偏移
  load-zero               显式启用已保存的工作零点
  clear-zero              停用并删除已保存的工作零点
  home                    回 HOME；随后停用工作零点
  stop                    停止并退出（真实串口模式发送 M410）
  help                    显示本说明
  quit                    退出

仿真运动即时完成，不模拟碰撞、加速度或机械臂可达性。
真实串口模式下按 Ctrl+C 会尝试发送 M410；实体急停仍应保持可用。
"""


def show_status(control, position=None):
    x, y, device_z, e = control.position() if position is None else position
    work_z = control.work_z(device_z)
    work_text = "未设零点" if work_z is None else "%.3f mm" % work_z
    print("设备坐标  X=%8.3f  Y=%8.3f  Z=%8.3f  E=%8.3f mm" % (x, y, device_z, e))
    print("工作坐标  Z=%s  (设备 Z 零点=%s)" % (
        work_text,
        "未设定" if control.work_zero_device_z is None else
        "%.3f mm" % control.work_zero_device_z))
    print("手动速度  %.3f mm/min    点动步长  %.3f mm" %
          (control.feedrate, control.step_mm))


def run_command(control, words):
    cmd = words[0].lower()
    args = words[1:]
    if cmd in ("quit", "exit", "q") and not args:
        return False
    if cmd in ("help", "?") and not args:
        print(HELP)
    elif cmd == "status" and not args:
        show_status(control)
    elif cmd == "speed" and len(args) == 1:
        control.set_feedrate(args[0])
        print("速度 = %.3f mm/min" % control.feedrate)
    elif cmd == "step" and len(args) == 1:
        control.set_step(args[0])
        print("步长 = %.3f mm" % control.step_mm)
    elif cmd == "jog" and len(args) == 2:
        delta = control.step_mm if args[1] == "+" else -control.step_mm if args[1] == "-" else args[1]
        show_status(control, control.jog(args[0], delta))
    elif cmd == "axis" and len(args) == 2:
        show_status(control, control.axis_to(args[0], args[1]))
    elif cmd == "goto" and len(args) == 3:
        show_status(control, control.goto(*args))
    elif cmd == "zero-z" and not args:
        zero = control.zero_at_current()
        print("已将当前设备 Z=%.3f mm 设为工作 Z=0，并保存到 %s" %
              (zero, control.profile_path))
        show_status(control)
    elif cmd == "load-zero" and not args:
        zero = control.load_zero()
        print("已激活保存的工作零点：设备 Z=%.3f mm；请确认末端模块和工作台未变化" % zero)
        show_status(control)
    elif cmd == "clear-zero" and not args:
        control.clear_zero()
        print("工作零点已停用，保存的偏移已删除")
    elif cmd == "home" and not args:
        if isinstance(control.arm, SimulatedArm):
            print("仿真坐标正在复位到 HOME")
        else:
            print("正在回 HOME；请保持机械臂周边净空")
        show_status(control, control.home())
        print("工作零点已停用；需要时重新执行 zero-z")
    elif cmd == "stop" and not args:
        control.arm.quickstop()
        print("已停止；真实串口模式请核对实际位置后重新连接")
        return False
    else:
        raise ManualControlError("命令或参数不正确；输入 help 查看用法")
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="DexArm 交互式手动控制台")
    parser.add_argument("--mode", choices=("sim", "real"), default="sim",
                        help="默认 sim 仿真；real 才打开 DexArm 串口")
    parser.add_argument("--port", default="/dev/ttyS2")
    parser.add_argument("--baud", type=int, default=1000000)
    parser.add_argument("--height-file", default=None)
    parser.add_argument("--state-file", default="~/.local/state/dexarm/simulator.json",
                        help="仅仿真使用的坐标状态文件")
    parser.add_argument("--feed", type=float, default=600.0, help="默认速度 mm/min")
    parser.add_argument("--step", type=float, default=1.0, help="默认点动步长 mm")
    args = parser.parse_args(argv)

    height_file = args.height_file or (
        "~/.config/dexarm/sim_work_height.json" if args.mode == "sim" else
        "~/.config/dexarm/work_height.json")
    arm = SimulatedArm(args.state_file) if args.mode == "sim" else DexArm(
        args.port, baudrate=args.baud)
    try:
        control = ManualController(arm, height_file, args.feed, args.step)
        arm.connect()
        control.prepare()
        if args.mode == "sim":
            print("仿真手动控制已启动；未打开任何串口，状态文件：%s" % arm.state_path)
            print("仿真只计算坐标，不验证运动可达性或碰撞")
        else:
            print("DexArm 手动控制已连接：%s @ %d 8N1" % (args.port, args.baud))
            print("不会自动 HOME；首次移动前请确认机械臂位置和工作空间")
        try:
            saved = control.saved_zero()
            if saved is not None:
                print("保存的工作零点：设备 Z=%.3f mm（未激活，可用 load-zero）" % saved)
        except (ManualControlError, OSError, ValueError) as exc:
            print("工作高度配置未加载：%s" % exc)
        show_status(control)
        print(HELP)
        while True:
            try:
                line = input("dexarm> ").strip()
                if not line:
                    continue
                words = shlex.split(line)
                if not run_command(control, words):
                    break
            except (ManualControlError, ValueError, OSError) as exc:
                print("输入错误：%s" % exc)
            except (TransportError, DexArmError) as exc:
                print("通信/坐标错误：%s" % exc, file=sys.stderr)
                print("会话已停止；核对位置和设备状态后再连接", file=sys.stderr)
                return 2
            except KeyboardInterrupt:
                if args.mode == "real":
                    print("\n操作中断，尝试发送 M410 快速停止…", file=sys.stderr)
                    try:
                        arm.transport.send_raw(b"M410\r\n")
                    except Exception as exc:
                        print("M410 发送失败：%s；请使用实体急停" % exc, file=sys.stderr)
                else:
                    print("\n仿真操作中断", file=sys.stderr)
                return 130
            except EOFError:
                print()
                break
        return 0
    except (TransportError, DexArmError, OSError, ValueError) as exc:
        print("启动失败：%s" % exc, file=sys.stderr)
        return 2
    finally:
        arm.close()


if __name__ == "__main__":
    sys.exit(main())
