# HEXBOT：庐山派 K230 机械臂书写系统

HEXBOT 以庐山派 K230 为控制主机，通过按键板和 OLED 选择书写任务，经串口向 DexArm 发送 GCode，并用传送带轴 E 扩展书写范围。任务可以使用预先生成并校验的 GCode；没有对应文件的内置任务由 Gwrite 在设备上生成轨迹。网页端提供图像到书写轨迹的处理入口，目前模型分析依赖远程大模型服务；网页手动控制区是仿真界面，不直接驱动机械臂。

## 文档入口

- [部署指南](docs/部署指南.md)：获取源码、运行环境、软件安装顺序，以及待补充的四组硬件接线。
- [按键操作指南](docs/按键操作指南.md)：任务列表、轴点动、纸面 Z 零点和停止操作。
- [故障处理指南](docs/故障处理指南.md)：掉线、串口与任务错误的排查和恢复。

## 工作流程与架构

```text
图片／文字与轨迹数据
  ├─ 网页处理流程：远程模型分析 → 轨迹 JSON → GCode
  ├─ 预生成任务：task.gcode + task.plan.json
  └─ Gwrite：没有对应 GCode 的内置任务现场生成轨迹
                              ↓
                    K230 任务菜单与 OLED
                              ↓
                校验任务、Z 零点和实际坐标
                              ↓
               DexArm 串口事务层（逐条等 ok）
                              ↓
                 机械臂 XYZ ＋ 传送带 E
```

核心组件：

| 目录 | 作用 | K230 上的主要位置 |
| --- | --- | --- |
| `research/hexbot_task_menu_k230.py`、`communication_test/` | 按键扫描、OLED 显示、任务选择与轴控制 | `/root/hexbot_task_menu.py`、`/root/hexbot_matrix_keypad`、`/root/oled_text.py` |
| `dexarm_control/dexarm/` | 串口收发、位置读取、手动操作、GCode 校验与流式执行 | `/opt/dexarm/dexarm/` |
| `gwrite_deploy/`、`research/Gwrite_upstream/` | K230 本地 Gwrite 生成器及字形数据 | `/opt/gwrite/` |
| `output/json_gcode_tasks_20261022/` | 已生成的独立任务、计划文件和预览 | `/root/hexbot_tasks/precomputed/` |
| `network_setup/` | Wi-Fi、远程连接和网页服务启停管理 | `/opt/writeapi/network_manager.py` 等 |
| `writeapi_deploy/`、`writeapi/` | 图像与轨迹网页处理流程 | `/opt/writeapi/` |

书写执行前，程序核对任务文件哈希、GCode 全路径、纸面 Z 零点、工作区、设备身份及当前坐标。`ok` 表示设备接受指令；长任务每最多 8 条运动就核对一次 `Real position`。串口超时后不会重发可能已执行的运动，也不会从中间自动续写。一次已确认的长任务完成了 8,846/8,846 条指令；记录见[长任务上线检查](dexarm_control/docs/长任务上线检查_20261022.md)。

## 当前边界

纸面 Z 零点需要在实际纸面设置；菜单服务或 K230 重启后须重新设置。E 坐标是控制器坐标，不是已测量的机械端点。网页上的机械臂手动控制目前仅为仿真。仓库仅收录部署和复现当前任务所需的研究脚本与输出；部署时按[部署指南](docs/部署指南.md)选择运行文件，不直接将整个目录复制到板端。Gwrite 上游源码需按部署指南单独拉取。

## 未来方向

计划将当前远程调用大模型的环节替换为量化后的本地推理模型。目前正在设计方案并考虑创新点；后续将依据实际改进效果迭代轨迹生成与控制，增强书写风格表现。
