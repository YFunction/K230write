# 安全说明

## 绝不提交到 Git

- `/opt/writeapi/engine/.env` 或任何 `.env` / `.env.*`
- `/opt/writeapi/data/model_profiles.json`、`model_keys.json` 及其他模型密钥文件
- `/etc/hexbot-control-web.conf`
- `/etc/netplan/*.yaml`（包含 Wi-Fi 密码）
- `/etc/k230-network.json`、`/etc/hexbot-wifi.json`
- SSH、Tailscale、GitHub 的私钥、Token、认证配置
- 任何 `*.pem`、`*.key`、`*.p12`、`*.pfx`、`id_rsa*`、`id_ed25519*`

`writeapi/model_keys.py` 和 `writeapi/model_registry.py` 是读取密钥的**程序代码**，
不是密钥本身；但 `writeapi/data/` 下的密钥存储文件必须排除。

## 提交前检查

```sh
git status --short
git diff --cached --name-only
python3 scripts/check_no_secrets.py
```

扫描脚本只做常见模式检查，不能替代人工审核。

## 凭据暴露后的处理

如果密钥或密码曾经进入 Git 历史，仅删除当前文件不够：需要立即在对应服务商处轮换
密钥，并清理历史或重建仓库。测试 Wi-Fi 密码也在部署手册中，仓库必须保持私有；
如果要公开仓库，先更换该 Wi-Fi 密码并清理历史。

## 字体与第三方数据

毛笔字体、Gwrite 字形骨架和可选的标准笔顺数据分别受其各自许可证约束。仓库包含
字体文件不等于取得对所有用户的再分发许可；分发前请确认授权。
