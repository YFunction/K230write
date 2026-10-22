# K230 网络与服务器开机管理

## 当前部署

K230 的 Ubuntu 通过 `wlan0` 上网，串口控制台为 PC 的 COM7（115200，8N1）。`k230-network-manager.service` 已设为开机启动，每 60 秒检查一次网络。它按以下顺序尝试：

1. `WHU-STU`：目前实测可关联、取得 IPv4 地址并访问外网。
2. `WHU-WLAN`：保留为第二个校园网候选。此前可关联，但测试时 DNS/登录未通过，且接入点曾拒绝关联。
3. `WHU-WLAN-5G`：仅在 K230 能扫描到该 SSID 时尝试；当前没有扫描到它。
4. `YFunction`：校园网不可用或登录失败时的回退热点。配置已写入，但测试期间 K230 未扫描到该热点，因此关联尚未实测。

校园网关联成功后，管理进程先访问 `https://example.com/` 验证外网。如果不通，就使用已有的 `/root/whu_portal_login.py` 和保存在 K230 上的校园网账号登录，再验证外网。登录失败后 10 分钟才再次提交同一 SSID 的账号，避免连续重试；Wi-Fi 关联失败则下一个周期继续尝试。热点也需要通过外网 HTTPS 验证。

`writeapi-web.service` 的直接开机启动已关闭。网络管理进程仅在外网验证通过后启动它；所有候选网络均无法通过验证时会停止它。Tailscale 仍由原有的 `tailscaled.service` 自行启动，其 Serve 配置指向本机网页服务的 `127.0.0.1:8080`。

## K230 上的文件

| 文件 | 用途 | 权限 |
| --- | --- | --- |
| `/etc/netplan/50-wifi.yaml` | 四个 SSID 和 YFunction Wi-Fi 密码 | `0600 root:root` |
| `/etc/k230-network.json` | 校园网登录凭据 | `0600 root:root` |
| `/opt/writeapi/network_manager.py` | 选网、登录、外网检测、服务器启停 | `0644 root:root` |
| `/etc/systemd/system/k230-network-manager.service` | 开机启动单元 | `0644 root:root` |
| `/root/whu_portal_login.py` | 原有校园网门户登录脚本 | `0600 root:root` |

工作区对应源码位于 `network_setup/`；串口传输工具位于 `communication_test/k230_serial_exec.py` 与 `communication_test/k230_serial_upload.py`。工作区源码不含密码。更新 K230 凭据时，只修改板上的 root 专用配置，并重启网络管理服务。

## 查看运行状态

在 K230 shell 中执行：

```sh
systemctl status k230-network-manager.service --no-pager
journalctl -u k230-network-manager.service -f
wpa_cli -i wlan0 status
systemctl is-active writeapi-web.service
systemctl is-active tailscaled.service
```

网页在板上为 `http://127.0.0.1:8080/`。Tailscale Serve 目前映射 `http://100.120.25.87:8080/`；设备的 Tailscale IP 日后可能变化，需以 `tailscale ip -4` 和 `tailscale serve status` 为准。查看网页本地响应可运行：

```sh
wget -qS -O /dev/null http://127.0.0.1:8080/ 2>&1 | head
```

## 重启和维护

```sh
sudo systemctl restart k230-network-manager.service
sudo systemctl enable k230-network-manager.service
sudo netplan generate && sudo netplan apply
```

修改 `/etc/netplan/50-wifi.yaml` 后再运行 `netplan generate` 和 `netplan apply`。修改 `/etc/k230-network.json` 后重启网络管理服务，让它重新读取凭据。不要把这两个配置文件及其内容提交到工作区或公开日志。

若某个网络已关联但服务器仍未启动，先看管理日志里的外网检测与门户登录结果。门户脚本只在 HTTPS 验证失败时运行；校园网门户页面若改版，须重新检查 `/root/whu_portal_login.py` 的页面解析和接口。若 YFunction 一直无法连接，先在 K230 上执行 `wpa_cli -i wlan0 scan_results`，确认热点可见；当前现场扫描尚未发现该 SSID。

## 本次验证记录（2026-10-01）

- COM7 已进入 K230 Ubuntu shell。
- `WHU-STU` 关联成功，获得 `10.133.128.170`；外网 HTTPS 返回 200。
- 管理服务 `enabled` 且 `active`；网页服务直接开机项 `disabled`，由管理服务启动后为 `active`。
- 本机网页返回 HTTP 200；PC 通过 Tailscale 地址访问网页也返回 HTTP 200。
- 重启 K230 后，PC 再次通过 Tailscale 地址访问网页返回 HTTP 200，确认开机自动恢复。
- YFunction 热点未出现在 K230 扫描结果中，因此尚无法验证回退连接。
