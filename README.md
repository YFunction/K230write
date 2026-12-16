# HEXBOT：庐山派 K230 机械臂书写系统

HEXBOT 以庐山派 K230 为控制主机，控制 DexArm 机械臂与传送带 E 轴完成书法书写。
系统提供两套控制入口：

- **网页控制页**：K230 局域网 `http://<K230-IP>/`，支持读取/设置纸面 Z0、Z/E 点动、
  归位、预生成任务、自定义 1～8 个汉字书写，以及模型管理。
- **OLED 按键菜单**：在实体 4×4 按键板上选择预生成任务、执行 Gwrite 本机生成、
  手动控制 Z/E 轴。

图像/文字到书写轨迹的分析由本机写入服务完成，当前版本通过远程视觉/提示词模型
生成轨迹。网页生成轨迹不会自动启动机械臂；实际运动由控制页显式发起。

## 从这里开始

- **[部署手册](docs/部署手册.md)**：完整的 K230 部署步骤，包括
  **开机自动连接 Wi-Fi `Test`（密码 `998244353`）**、接线、服务安装、模型密钥配置、
  首次验收、Gwrite 可选安装和故障处理。
- [按键操作指南](docs/按键操作指南.md)：任务列表、轴点动、纸面 Z 零点和停止。
- [故障处理指南](docs/故障处理指南.md)：掉线、串口与任务错误的排查和恢复。

## 架构

```text
图片／自定义文字
  └─ writeapi（远程模型分析）→ 轨迹 JSON → GCode
                                    ↓
预生成任务（task.gcode + task.plan.json）──┬─→ 网页控制页
没有预生成文件的内置任务（Gwrite）──────────┼─→ OLED 任务菜单
                                            ↓
                                  共享串口锁 / 事务层
                                            ↓
                                  DexArm XYZ ＋ 传送带 E
```

网页服务 `hexbot-control-web.service` 与 `hexbot-task-ui.service` 使用同一把
`/run/lock` 串口锁；一方使用机械臂时，另一方会拒绝并发操作。网页服务默认以
`/dev/ttyS3`、1,000,000 baud 打开 DexArm；改线时通过 `/etc/hexbot-arm.conf` 指定
`/dev/ttyS2` 或 `/dev/ttyS3`。

## 仓库结构

| 目录 | 作用 | K230 上的位置 |
| --- | --- | --- |
| `control_web/` | 局域网书写控制页面、控制器、自定义任务转换、轮询页面预览 | `/opt/hexbot-web/control_web/` |
| `dexarm_control/` | DexArm 串口事务层、GCode 校验与流式执行、测试和文档 | `/opt/dexarm/`、`/opt/hexbot-web/dexarm_control/` |
| `writeapi/` | 轨迹分析网页服务、模型管理与配置文件 | `/opt/writeapi/` |
| `research/hexbot_task_menu_k230.py` | OLED 菜单程序 | `/root/hexbot_task_menu.py` |
| `communication_test/` | OLED 驱动、矩阵按键源码和界面测试工具 | `/root/`（经部署手册选择文件） |
| `gwrite_deploy/` | 可选 Gwrite 本机生成器的构建与安装脚本 | 可选 `/opt/gwrite/` |
| `output/json_gcode_tasks_20261022/` | 18 个已校验预生成任务 | `/root/hexbot_tasks/precomputed/` |
| `docs/` | 部署、按键、故障处理文档 | — |
| `scripts/check_no_secrets.py` | 提交前的基础密钥扫描 | — |

大体积第三方数据（Gwrite 字形数据、`writeapi/engine/hanzi_data`、模型密钥文件、运行
日志等）不放入 Git。部署手册给出了获得可选组件和配置密钥的步骤。

## 执行安全

- 书写前核对任务文件哈希、纸面 Z0、工作区、设备身份、滑轨起点与当前坐标。
- `ok` 只表示设备接受指令；长任务每最多 **8 条运动** 就用 `M400`/`M114` 核对
  `Real position`。不要随意调大该窗口；它曾与偶发的串口应答超时有关。
- 串口超时、报错或停止后不会自动重发已可能执行的运动，也不会从中间续写。
- `M410` 是软件快停请求；串口失联时不能替代现场的实物急停/断电。
- 纸面 Z0 是运行时状态；服务或系统重启后必须在当前纸面重新设置。

## 密钥与分发注意

仓库采用 `.gitignore` 排除 `.env`、`model_profiles.json`、`model_keys.json`、Wi-Fi
配置、SSH/Tailscale 密钥及运行时数据。**切勿把任何密钥文件或真实 API Key 提交到
GitHub**。部署手册按发布要求记录了 `Test` 测试 Wi-Fi 的密码，因此本仓库必须保持
私有；如需公开，必须先更换 Wi-Fi 密码并清理历史中的旧凭据。

部署所用的毛笔字体和第三方字形数据分别受其许可证约束，请确认用户分发权限。
