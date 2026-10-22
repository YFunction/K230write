# Gwrite on the Lushan Pi K230

This deployment stores the upstream Gwrite character skeleton data and its C++
G-code generation core under `/opt/gwrite`. It builds only `hanzi.cpp` plus the
small K230 command-line entry point; the upstream serial controller is not
linked. The OLED menu loads checked paper-zero GCode tasks from
`/root/hexbot_tasks/precomputed/<task_id>/`, together with each task's
`task.plan.json`. A matching GCode replaces its Gwrite preset; a preset with no
matching GCode is rendered on demand through Gwrite. The shared checked GCode
loader is installed at `/opt/dexarm/dexarm/gcode_loader.py` and sends commands
to DexArm UART2 only after plan, hash, workspace, saved-zero, device identity,
and starting-position checks.

## Pipeline

`hanzi_data/<character>.json` provides stroke medians. Gwrite identifies stroke
segments, applies Catmull–Rom interpolation, the configured pressure/Z profile,
backstrokes, stroke personalization and smoothing, then writes G0/G1 commands.
The K230 adapter removes G17/M30, sets travel feed to 3000 mm/min and writing
feed to 1000 mm/min, and checks the task-menu coordinate/feed limits and safe
annulus. The task menu validates the generated commands a second time before
opening DexArm UART2. The C++ generator's scratch output is removed immediately
after parsing; no persistent G-code file is created for the built-in tasks.

## OLED task workflow

The six presets are `春暖花开`, `山清水秀`, `风和日丽`, `厚德载物`,
`宁静致远`, and `新年对联`. A matching precomputed GCode runs through the
checked loader; otherwise the menu generates and validates a Gwrite trajectory
when K1 is held. Select tasks with K2/K3 and open details with K1. Set the
paper-Z zero from the K12 axis-control page before writing. Long task
names scroll across the OLED title row. K5 or K16 requests a stop during an
active move. The menu also keeps virtual `M114` position and `M115`
firmware queries.

## 实体按键布局与轴控制

下表按照片中的实体位置排列；每行从左到右，最上方是 K16–K13。
“长按”指按住至少 1.5 秒。任务详情中的 K1 按住至少 1 秒启动任务。

| 左侧 | 左中 | 右中 | 右侧 |
|---|---|---|---|
| **K16** 停止当前运动 | **K15** 预留 | **K14** 切换点动步长 | **K13** 长按将当前 Z 设置为纸面 Z0 |
| **K12** 从任务列表进入轴控制 | **K11** Z+ 点动 | **K10** E+ 点动（滑轨向世界 X+） | **K9** 刷新 Z/E 坐标 |
| **K8** 预留 | **K7** Z− 点动 | **K6** E− 点动（滑轨向世界 X−） | **K5** 停止当前运动 |
| **K4** 返回 | **K3** 上一任务 | **K2** 下一任务 | **K1** 任务详情／在详情长按启动 |

K11/K7、K10/K6、K9、K13–K14 在轴控制页生效；K3/K2/K1 在任务列表或
详情页按上表生效。轴控制页显示设备 Z、当前 E 坐标、点动步长及 Z0
是否已设置。K14 循环选择 0.1、0.5、1、5、10、20 mm；每次松开点动键
只发起一步。只有笔尖位于实际纸面时才可长按 K13 设纸面零点。
K5/K16 在执行任务或点动时请求 M410 快停。
手动 Z 点动使用 F6000（原 F3000），手动 E 点动使用 F1200（原 F300），
单位均为 mm/min。K14 选择的每步距离和按键方向保持不变；实际用时
还受设备加速度、固件限速和坐标回读耗时影响。

E 是传送带轴的**当前控制器坐标**，开机或复位后不能当作固定的物理
端点。E+ 已通过实测对应世界 X+。手动 E 点动与纸面 Z0、设备 Z
高度及 X/Y 位置无关，无需先设置 Z0；如果笔尖接触纸面，移动滑轨
可能拖动纸张或笔尖。程序会核对 E 步距 170.4、传送带计时器停止状态
与每段移动后的实测坐标；
单段 E 移动最多 10 mm，20 mm 点动会分两段执行。滑轨物理端点尚未
测定，请在可观察机械运动时使用点动；软件不把 M114 的 E 数值当作
端点保护。轴控制仅移动机械臂和传送带轴，不使用 Pen 模块。

纸面 Z0 只通过 K13 设置一次，设置时会保存并用于本次菜单会话的
书写任务。菜单服务或设备重启后须重新在实际纸面设置 Z0；旧记录
不会在界面中自动激活。书写任务内部读取当前已保存的 Z0 配置，
这不是单独的“载零”操作，也不影响手动 E 点动。

Paper-zero plans are rebased to the live conveyor-axis E coordinate reported by
M114 each time a task starts; the old temporary E[-270,210] reference is not
used as an absolute device limit. The menu accepts forward task spans up to
1000 mm (the current imported set tops out at 810 mm) and validates every plan
before execution. This is the loader's logical span limit, not a measurement of
the rail's physical endpoint. The menu does not issue a motion command while
importing or refreshing the task list.

长书写任务通过共享加载器逐条等 `ok`。由于 `ok` 不表示电机已到位，
加载器最多连续发送 8 条未核对的运动指令，然后用 `M400` 与 `M114`
确认坐标后再继续。超时后的命令是否执行过无法仅凭串口判断，因此
不会自动重发或从中途续写；运行报告分别记录已收到 `ok` 与已确认
到位的指令数。
`M114` 的第一行是规划坐标，`Real position` 行是控制器报告的实际
电机坐标；运动尚未结束时两者可能不同。加载器只用后者核对到位，
若仍在运动就继续等待，超过时限则报告目标和实际坐标。

书写任务启动时会先核对纸面 Z0、当前 XY 与任务工作区。若当前 Z 高于纸面，
程序会在当前位置将 Z 调整到纸面上方至少 20 mm，再在该高度移动 XY，
最后到达任务起点高度；即使先前抬到纸面上方 110 mm，也无需手动降到
某个固定窗口。每一步都等待 M114 实测坐标到位。若当前位置低于纸面
超过 2 mm、XY 在任务工作区外或空移路径越界，任务仍会停止并显示
具体原因。

## On-device commands

```sh
gwrite --list
gwrite --render --text '福'
```

`--render --text` writes validated G-code to stdout without saving a task. It
accepts 1–8 characters present in the installed dataset and centers and scales
them to the safe area. The pipeline uses work Z=0, pen-down Z=-1 mm, pen-up
Z=0 mm, travel Z=10 mm, writing feed 1000 mm/min, and travel feed 3000 mm/min.

## Source and licensing

Upstream: https://github.com/YFunction/Gwrite (deployed from commit 44eeb0b).
The upstream README describes `medians`-based G-code generation and the
interpolation, pressure-profile, and smoothing stages. Its license note says
the font skeletons derive from AR PL fonts and remain subject to the Arphic
Public License; the upstream `license.md` and all `APL/*/ARPHICPL.TXT` texts
are kept with the data. The upstream source-code license note is also retained.

## Files

- `/opt/gwrite/hanzi_data/`: upstream character JSONs plus `graphics.txt` and
  `pre.json` (9,623 JSON files total, including `pre.json`).
- `/opt/gwrite/src/hanzi.cpp`, `/opt/gwrite/include/`: generator source and JSON
  library.
- `/opt/gwrite/config/`: upstream smoothing settings, retained verbatim.
- `/opt/gwrite/bin/gwrite-gcode`: native RISC-V generator core.
- `/opt/gwrite/bin/gwrite.py`: safe generator adapter, including `--render`.
- The six built-in OLED tasks render only when selected and do not create
  persistent `.gcode` files.
