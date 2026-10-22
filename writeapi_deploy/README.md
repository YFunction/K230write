# K230 书法网页部署

网页已部署到 K230 的 `/opt/writeapi`。开机由 `k230-network-manager.service` 验证网络后启动 `writeapi-web.service`，再通过 Tailscale Serve 向 tailnet 提供 `8080` 端口。网络配置和诊断见 [网络管理文档](../network_setup/README.md)。

- 网页：`http://100.120.25.87:8080/`
- SSH：`ssh -p 2222 root@100.120.25.87`
- 状态：`systemctl status writeapi-web`、`tailscale serve status`
- 日志：`journalctl -u writeapi-web -n 100 --no-pager`
- 生成文件：`/opt/writeapi/data/jobs/<任务ID>/`

当前首页是简化展示页：可选择已渲染的成语图片或上传图片；只有点击分析才运行模型 pipeline。最终二维轨迹保持源图长宽比例，以颜色表示下笔深度、以笔画起点数字表示顺序，并对模型关键点进行限幅贝塞尔曲线渲染，使转角更圆滑。缓存按输入图片哈希及分析设置保存关键点，再次分析同一图片时可复用关键点而不重复调用模型。网页可输入并保存 MicuAPI 和 DeepSeek 密钥，存储于 `/opt/writeapi/data/model_keys.json`；原有 `/opt/writeapi/engine/.env` 继续作为有效密钥来源。

原有五阶段页面保留在 `/advanced`，支持“汉字直接渲染”和“上传现有图片”两种输入。直接渲染复用原 GUI 的 512×512 白底黑字 TTF 排版逻辑；可选板载文泉驿字形或原项目的端宁草书字体，点“直接渲染预览”只生成图片、不调用模型，点“运行完整流程”才把该图片送入后续分析。完整版 `bundle.zip` 包含原项目草书字体；增量 `update.zip` 不含字体，板上需先安装到 `/opt/writeapi/fonts/DuanNingCaoShu-2.ttf`。

页面“给 DeepSeek 的原始提示词 / 额外要求”文本框对应原 GUI 的 `extra_var`，传给打包版 `run.py --prompt-literal --prompt <文本>`。DeepSeek 使用这段文本设计完整提示词；生成结果保存为 `result_prompt.txt`，随后作为 Astra 的 System Prompt。若 DeepSeek 失败，原程序会回退内置提示词；网页在结果 JSON 中显示实际的 `prompt_source`，控制台也会显示回退警告。留空时 DeepSeek 使用通用要求，仍会生成完整提示词。

高级页按原 GUI 的五阶段顺序展示：①上传图片；②实际使用的提示词；③原始笔画关键点与完整 JSON；④C2 插值及均匀重采样轨迹；⑤按生成的 GCode 解析出的最终工作区路径与完整 GCode。额外显示原图/重建对比图。运行控制台每 1.5 秒读取 `process.log`，逐行展示源程序的 stdout/stderr。各阶段文件一出现就可查看或下载；任务串行执行。网页不会向机械臂发送运动指令；目前 DexArm 已断开。

## 手动控制网页（仿真）

首页顶部新增“机械臂手动控制”区。它显示仿真设备 X/Y/Z、工作 Z、速度和点动步长；支持 X/Y/Z 正负点动、分别移动到 X/Y/工作 Z、一次移动到 XYZ、将当前位置设为工作 Z=0、显式加载或清除零点，以及将仿真坐标复位到 HOME。工作 Z 未设零点时，网页不允许按工作 Z 进行目标移动。单次点动最多 20 mm；网页速度范围为 1–6000 mm/min，步长范围为 0.1–20 mm。

后端仅创建 `dexarm.simulator.SimulatedArm`，复用 `/opt/dexarm/dexarm/manual.py` 的工作高度换算逻辑。`GET /api/manual` 读取仿真状态；`POST /api/manual` 执行网页操作。两者均不打开 `/dev/ttyS2`，不发送 G-code。网页仿真坐标与零点分别存于 `/opt/writeapi/data/manual_sim/state.json` 和 `work_height.json`，由 `writeapi` 服务账号写入；终端版 `dexarm-manual-sim` 使用 root 家目录中的独立状态。服务重启后坐标仍保存，已保存的零点需在网页上再次点击“加载已保存零点”才激活。网页仿真不代表实机可达性或碰撞检查。

2026-10-01 已经通过 COM7 将 `web_app.py`、`templates/index.html`、`static/style.css`、`static/manual.js` 部署到 K230，并重启 `writeapi-web.service`。原网页文件备份于 `/opt/writeapi/backup-20261001-manual/`。服务为 `active`；板上 `GET /api/manual` 返回 `mode=simulation` 和初始坐标，首页 HTML 包含手动控制区，`manual.js` 可读取。电脑经 Tailscale 请求该接口返回 HTTP 200；网页 API 依次执行 Z 点动 −1 mm、设零点、移动到工作 Z=3 mm，返回设备 Z=2 mm / 工作 Z=3 mm。随后已将网页仿真坐标和零点恢复初始状态。

每次任务保存到 `/opt/writeapi/data/jobs/<任务ID>/`，包括 `user_prompt.txt`（网页输入）、`result_prompt.txt`（模型实际使用）、`result.json`、`result_raw.png`、`result_smooth.png`、`result_path.png`、`result_depth.png`、`result.gcode`、`result_compare.png`、`process.log`。关键点缓存位于 `/opt/writeapi/data/keypoint_cache/`。浏览器刷新后可通过本地保存的任务 ID 恢复；服务重启后，已完成任务会根据板上文件恢复展示，重启时仍在运行的任务需要重新提交。

`D:\writeAPIversion` 的根项目是 GitHub API Key 扫描器，子目录「书法笔迹提取程序」才是这里部署的图像→GCode 流程。源项目没有 HTML/JS 网页，现有 `gui.py` 是 Tkinter 桌面程序；`web_app.py`、`templates/index.html`、`static/style.css` 是为 K230 新建的轻量网页。

本地 `prepare_bundle.py` 只打包运行所需代码和逐字笔顺数据，不打包 `.env`、输出或缓存。板上 `.env` 只存默认流程用到的两个 API Key，属主为 `writeapi`，权限 600。不要把 `.env` 或 `/opt/writeapi/data/jobs` 暴露为静态文件目录。

更新流程：运行 `py -3.13 D:\K230\writeapi_deploy\prepare_bundle.py`、`py -3.13 D:\K230\writeapi_deploy\make_update.py`，然后 `powershell -NoProfile -ExecutionPolicy Bypass -File D:\K230\writeapi_deploy\deploy_update.ps1 -Port COM7`。增量包会包含 `static/manual.js`，并覆盖网页、阶段渲染脚本和带 `--prompt-literal` 的 `run.py`；板上 `.env` 不会被覆盖。网页仿真还依赖板上 `/opt/dexarm/dexarm/` 中的手动控制与仿真模块，更新或重建系统时应一并部署。

2026-10-13 简化展示页已通过 COM7 更新到板上。再次更新此页面时，运行 `python D:\K230\writeapi_deploy\make_showcase_update.py`，再运行 `powershell -NoProfile -ExecutionPolicy Bypass -File D:\K230\writeapi_deploy\deploy_update.ps1 -Port COM7 -Archive D:\K230\writeapi_deploy\showcase_update.zip`。该包取自 `D:\K230\writeapi`，只含程序、页面、成语预览图和关键点缓存模块，不含 `.env`、字体、密钥或任务数据。板上旧程序备份为 `/opt/writeapi/backup-20261013-showcase/files.tgz`。更新后经 Tailscale 直连检查：首页 200、`/health` 为 ok、MicuAPI 与 DeepSeek 密钥状态均为已设置。

校园网登录及 YFunction 回退由网络管理服务自动处理。查看状态：`journalctl -u k230-network-manager.service -n 100 --no-pager`。
