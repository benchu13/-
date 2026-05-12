# VPS 24 小时部署教程

这份教程适合把 `crypto_funding_spread_monitor.py` 部署到一台 VPS 上，24 小时实时监控币圈资金费率和价差，并把警报推送到飞书或企业微信。

## 1. 买什么 VPS 更合适？

这个监控脚本很轻量：没有数据库、没有浏览器、没有机器学习模型。建议配置：

| 用途 | 推荐配置 | 说明 |
| --- | --- | --- |
| 只跑本脚本 | 1 vCPU / 512MB-1GB RAM / 10GB SSD | 足够 5-30 秒轮询一次。 |
| 同时跑多个机器人或日志较多 | 1-2 vCPU / 2GB RAM / 25GB SSD | 更稳，后续扩展空间更大。 |
| 不推荐 | 超低价 NAT VPS / IPv6-only VPS | 交易所 API、飞书、企微 webhook 可能网络不稳定或不可达。 |

### 推荐购买顺序

1. **新手优先：DigitalOcean / Vultr / Linode(Akamai)**  
   控制台简单、文档多、可选新加坡/东京/美国/欧洲节点，适合第一次部署。DigitalOcean 官方 Droplet 页面显示 Basic Droplet 从约 **$4/月** 起，并提供按秒计费/月封顶模式；实际下单前请以官方价格页为准。  
   参考：<https://www.digitalocean.com/pricing/droplets>

2. **追求性价比：Hetzner Cloud**  
   欧洲和部分海外节点性价比通常不错，但 2026 年 4 月起 Hetzner 对部分云服务器做过价格调整；如果你对账号验证、区域和网络可达性没问题，可以考虑。  
   参考：<https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/>

3. **节点选择建议**  
   - 面向亚洲用户：优先新加坡、东京、香港附近节点；注意部分便宜 VPS 到交易所 API 可能丢包或延迟高。
   - 面向欧美用户：美国西海岸、德国、荷兰通常都可以。
   - 不建议中国大陆机房：很多交易所 API、飞书/企微 webhook 的网络可达性和稳定性可能受影响。

> 买之前先确认：VPS 能访问 Binance / OKX / Bybit 等公开 API，也能访问飞书或企业微信 webhook。这个脚本只需要公网出站 HTTPS，不需要开放入站端口。

## 2. 创建 VPS

建议系统：**Ubuntu 24.04 LTS** 或 **Debian 12**。

最低配置可以选：

- 1 vCPU
- 1GB RAM
- 10GB+ SSD
- IPv4
- 按量/按月计费均可

创建后，拿到服务器 IP，用 SSH 登录：

```bash
ssh root@你的服务器IP
```

## 3. 安装基础环境

```bash
apt update
apt install -y python3 git ca-certificates curl nano
```

创建专用用户，避免长期用 root 跑进程：

```bash
useradd --system --create-home --shell /usr/sbin/nologin crypto-monitor
mkdir -p /opt/crypto-monitor
chown crypto-monitor:crypto-monitor /opt/crypto-monitor
```

## 4. 上传或拉取代码

如果代码在 Git 仓库里：

```bash
git clone 你的仓库地址 /opt/crypto-monitor
chown -R crypto-monitor:crypto-monitor /opt/crypto-monitor
```

如果你只是把当前目录里的文件传上去，可以在本地执行：

```bash
scp crypto_funding_spread_monitor.py README.md DEPLOY.md root@你的服务器IP:/opt/crypto-monitor/
scp -r deploy tests root@你的服务器IP:/opt/crypto-monitor/
```

然后在 VPS 上执行：

```bash
chown -R crypto-monitor:crypto-monitor /opt/crypto-monitor
chmod +x /opt/crypto-monitor/crypto_funding_spread_monitor.py
```

## 5. 先手动测试一次

```bash
cd /opt/crypto-monitor
python3 crypto_funding_spread_monitor.py --symbols BTCUSDT,ETHUSDT --alerts --once
```

如果能看到表格或交易所错误列表，说明脚本能运行。若全部交易所都报网络错误，优先换 VPS 区域或供应商。

## 6. 配置飞书或企业微信 webhook

把密钥写到 `/etc/crypto-monitor.env`，不要直接写进 systemd service 或 shell 历史。

### 飞书示例

```bash
cat >/etc/crypto-monitor.env <<'EOF_ENV'
WEBHOOK_TYPE=feishu
FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/你的-token
MONITOR_INTERVAL_SECONDS=5
FUNDING_HORIZON_HOURS=4
FUNDING_INTERVALS=aster=1,binance=4
EOF_ENV
chmod 600 /etc/crypto-monitor.env
```

如果飞书机器人开启签名校验，需要把启动命令改为额外带 `--webhook-secret`；或者先用不签名的机器人测试。

### 企业微信 / 企微示例

```bash
cat >/etc/crypto-monitor.env <<'EOF_ENV'
WEBHOOK_TYPE=wecom
WECOM_WEBHOOK_URL=https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=你的-key
MONITOR_INTERVAL_SECONDS=5
FUNDING_HORIZON_HOURS=4
FUNDING_INTERVALS=aster=1,binance=4
EOF_ENV
chmod 600 /etc/crypto-monitor.env
```

## 7. 用 systemd 做 24 小时运行

复制 service 模板：

```bash
cp /opt/crypto-monitor/deploy/crypto-monitor.service.template /etc/systemd/system/crypto-monitor.service
systemctl daemon-reload
systemctl enable --now crypto-monitor
```

查看运行状态：

```bash
systemctl status crypto-monitor --no-pager
```

实时看日志：

```bash
journalctl -u crypto-monitor -f
```

如果要重启：

```bash
systemctl restart crypto-monitor
```

如果要停止：

```bash
systemctl stop crypto-monitor
```

## 8. 推荐启动参数

### 全市场实时扫描 + 飞书/企微警报

systemd 模板默认等价于：

```bash
python3 /opt/crypto-monitor/crypto_funding_spread_monitor.py \
  --symbols ALL \
  --alerts \
  --webhook-type "$WEBHOOK_TYPE" \
  --interval "$MONITOR_INTERVAL_SECONDS" \
  --funding-horizon-hours "$FUNDING_HORIZON_HOURS" \
  --funding-intervals "$FUNDING_INTERVALS"
```

### 只看主流币，减少请求量

把 service 的 `ExecStart` 里的 `--symbols ALL` 改成：

```bash
--symbols BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT
```

然后执行：

```bash
systemctl daemon-reload
systemctl restart crypto-monitor
```

### 每轮都重复推送警报

默认同一个“警报类型 + 币种 + 做多交易所 + 做空交易所”只推送一次，避免刷屏。如果你希望每轮都发，在 `ExecStart` 末尾加：

```bash
--repeat-alerts
```

## 9. 更新代码

如果是 Git 部署：

```bash
cd /opt/crypto-monitor
git pull
python3 -m py_compile crypto_funding_spread_monitor.py
systemctl restart crypto-monitor
```

如果是手动上传，重新 `scp` 覆盖文件后：

```bash
chown -R crypto-monitor:crypto-monitor /opt/crypto-monitor
python3 -m py_compile /opt/crypto-monitor/crypto_funding_spread_monitor.py
systemctl restart crypto-monitor
```

## 10. 常见问题

### 1) 飞书/企微没有收到消息

- 确认脚本确实产生了新增警报；默认去重，旧机会不会重复发。
- 看日志：`journalctl -u crypto-monitor -f`。
- 确认 `/etc/crypto-monitor.env` 里的 URL 没有多余空格。
- 用 `curl` 测一下 webhook 是否可达。

### 2) 交易所 API 经常超时或 403

- 换 VPS 区域，优先新加坡、东京、美国、欧洲主流机房。
- 不要用过度廉价或被滥用严重的 IP 段。
- 把 `--interval` 调大到 10-30 秒，减少请求频率。

### 3) VPS 多大流量够？

一般够用。脚本请求的是公开 JSON 行情，不下载大文件；1TB/月流量对这个用途通常远远超过需求。

### 4) 需要 Docker 吗？

不需要。这个脚本只依赖 Python 标准库，直接用 systemd 最简单、最稳定。
