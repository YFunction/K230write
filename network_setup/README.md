# 可选：校园网自动切换与门户登录

本目录是**可选功能**，基础部署不需要它。基础部署的 Wi-Fi 开机自动连接直接使用
systemd-networkd + netplan，见[部署手册](../docs/部署手册.md)。本项目测试环境使用
`Test` 网络。

`k230-network-manager.service` 会在检测到校园网门户后调用
`/opt/writeapi/network_manager.py`，并据此启停 `writeapi-web.service`。如果已经按
部署手册直接启用 `writeapi-web.service`，不需要再启用这个服务；两者同时使用前应
明确谁负责启停网页服务。

## 文件

| 文件 | 说明 |
| --- | --- |
| `k230-network-manager.service` | 可选 systemd 单元，运行 `/opt/writeapi/network_manager.py` |
| `whu_portal_login.py` | 校园网门户登录脚本，凭据从环境变量读取 |
| `diagnose_whu.py` | 只读门户与连通性诊断，不打印凭据 |

真正的网络管理逻辑在当前 `writeapi/network_manager.py` 中，它随
`/opt/writeapi/` 一起部署；本目录不再保留旧版重复副本。

## 板端配置

启用前需要在板端准备（**这些文件不能加入 Git**）：

- `/etc/k230-network.json`：包含 `whu_user`、`whu_password`，权限 `0600`；
- `/etc/netplan/50-wifi.yaml`：配置候选 SSID 和正确密码，权限 `0600`；
- `/root/whu_portal_login.py`：从本目录复制并设置 `0600`；
- 外网连通性验证：管理服务会访问 `https://example.com/`，再决定是否启动
  `writeapi-web.service`。

安装本目录的 unit 后，用 `systemctl enable --now k230-network-manager.service`
启用。查看状态：

```sh
systemctl status k230-network-manager.service --no-pager
journalctl -u k230-network-manager.service -n 100 --no-pager
```

> 凭据、Wi-Fi 密码、Tailscale 登录信息和模型 API Key 只应保存在板端的受限文件中，
> 不要提交到仓库或公开日志。
