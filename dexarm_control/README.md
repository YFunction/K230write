# DexArm 串口控制系统（庐山派 K230 + Rotrics DexArm）

Windows 上加载并通过 COM3 执行 GCode：双击 [启动GCode加载器.cmd](启动GCode加载器.cmd)，使用步骤与当前纸面标定说明见 [GCode加载器](docs/GCode加载器.md)。界面启动不连接串口，发送前检查整份轨迹、当前位置及滑轨边界。

批量生成所有轨迹 JSON 的 GCode：双击 [批量JSON转GCode.cmd](批量JSON转GCode.cmd)。对联沿用 1.5 倍字格，上下联分成两个任务；独立福字按正前方工作区逐字最大化；Z0 为纸面，每个任务抬笔后沿滑轨回 E0。详见 [批量转换说明](docs/批量JSON转GCode.md)。

基于 K230（Ubuntu Linux）通过 UART2（`/dev/ttyS2`）用 ASCII G-code 控制 DexArm 机械臂的完整工具链。

## 目录结构

```
dexarm_control/
├── dexarm/                # Python 控制库（传输层 + 高层接口）
│   ├── __init__.py
│   ├── transport.py       # 串口事务收发层（ok 确认 / 超时 / 错误）
│   ├── arm.py             # DexArm 高层接口（查询/运动/模块/激光/气泵）
│   ├── manual.py          # 手动移动和工作 Z 高度偏移
│   └── simulator.py       # 无串口的仿真设备
├── tools/
│   ├── dexarm_probe.py    # 只读探测工具（M115/M2010/M2011/M114/M888）
│   ├── dexarm_cli.py      # 命令行控制工具（命名命令 + 原始 G-code）
│   ├── dexarm_manual.py   # 交互式手动控制台
│   ├── dexarm_selftest.py # 自动化自检（每项 ≥3 次）
│   └── k230_pinmux.c      # 引脚复用工具（GPIO11/12 → UART2）
├── docs/
│   ├── 接口文档.md        # 控制接口定义（必读）
│   ├── 串口控制审核与手动控制说明.md  # 审核结论和操作指南
│   └── 部署与硬件说明.md  # 接线 / 设备树 / 引脚复用 / 部署
├── deploy/
│   └── dexarm-pinmux.service  # 开机自动设置引脚复用
└── README.md
```

## 快速开始（在 K230 上）

```bash
# 当前阶段：仅运行仿真，不打开 /dev/ttyS2
python3 /opt/dexarm/tools/dexarm_manual.py --mode sim
```

Python 用法：

```python
from dexarm import DexArm

arm = DexArm("/dev/ttyS2", baudrate=1000000).connect()
print(arm.get_firmware_version())   # Firmware V2.4.4
print(arm.get_position())           # (x, y, z, e)
arm.home(); arm.sync()              # 回 HOME 并等待（会运动）
arm.move_to(x=0, y=250, z=20, feedrate=600); arm.sync()
arm.close()
```

## 文档

- 接口定义见 [docs/接口文档.md](docs/接口文档.md)
- 接线与部署见 [docs/部署与硬件说明.md](docs/部署与硬件说明.md)
- 审核、手动控制命令与工作高度见 [docs/串口控制审核与手动控制说明.md](docs/串口控制审核与手动控制说明.md)
- 当前仿真操作与部署见 [docs/仿真手动控制与部署.md](docs/仿真手动控制与部署.md)

## 关键参数

- 串口 `/dev/ttyS2`，波特率 **1000000**，8N1 无流控
- 命令行尾 `\r\n`，逐条等整行 `ok`
- 坐标单位 mm，`F`（feedrate）单位为 mm/min
- HOME = `X0 Y300 Z0`（M1112）
- 工作 Z 零点由 `zero-z` 在当前设备 Z 处设定；重启后需显式 `load-zero`
