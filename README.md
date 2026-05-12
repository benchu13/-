# Crypto Funding & Spread Monitor

一个免 API key 的**实时**命令行监控器，用于同时观察永续合约的：

- **资金费率差**：同一币种在不同交易所的 funding rate 差异。
- **价格价差**：同一币种在不同交易所的 mark/index/mid price 差异。
- **Top 5 一次性警报**：每轮实时扫描后，对“价差排名前 5”和“资金费收益排名前 5”的机会各警报一次，避免重复刷屏。
- **操作方向和预计收益**：警报会说明在哪个交易所做多、哪个交易所做空，并估算资金费收益、价差收敛收益和合计毛收益。

当前内置交易所：Binance、Aster、Hyperliquid、OKX、Gate.io、Bybit、Bitget（也接受 `byget` 作为 Bitget 别名）。

> 仅使用公开行情接口；结果是监控和研究信号，不是交易建议。交易前请自行确认盘口深度、手续费、资金费结算时间、提现/划转可用性、保证金、爆仓风险和地区限制。

如果你要部署到 VPS 24 小时运行，请看 [`DEPLOY.md`](DEPLOY.md)。

## 快速开始：实时监控 + Top 5 警报

```bash
python3 crypto_funding_spread_monitor.py --symbols ALL --alerts --interval 5
```

含义：

- `--symbols ALL`：扫描所有交易所返回的 USDT/USDC 永续合约。
- `--alerts`：开启警报。
- `--interval 5`：每 5 秒刷新一次，做到接近实时监控。
- 默认每个“币种 + 方向 + 类型”只警报一次；如果想每轮都重复提醒，加 `--repeat-alerts`。

## 示例警报

当价格和资金费满足条件时，会输出类似：

```text
警报！$BULLA 巨大价差套利机会：在 #Aster 做多，在 #币安 做空。当前价差 0.6000%（Aster 1.0000000 vs 币安 1.0060000）。资金费：Aster 每1小时 -2.0000%，币安 每4小时 -2.0000%；按持有 4 小时估算，资金费收益 6.0000%，若价差完全收敛，理论价格收益约 0.6000%，合计毛收益约 6.6000%。操作：1) 两边使用同等名义本金；2) 买低/卖高建立 delta-neutral；3) 预留保证金并检查手续费、滑点、深度、资金费结算时间；4) 价差收敛、资金费反转或风险超限时平仓。
```

这里的资金费计算逻辑是：

- 做多端资金费收益 = `-做多端 funding_rate × 持有小时数 / 做多端结算间隔`。
- 做空端资金费收益 = `做空端 funding_rate × 持有小时数 / 做空端结算间隔`。
- 例如：Aster 每 1 小时 `-2%`，币安每 4 小时 `-2%`，在 Aster 做多、币安做空，持有 4 小时：`-(-2%) × 4/1 + (-2%) × 4/4 = 6%`。

## 指定币种或交易所

监控指定币种：

```bash
python3 crypto_funding_spread_monitor.py --symbols BTCUSDT,ETHUSDT,SOLUSDT --alerts --interval 5
```

只看某几个交易所：

```bash
python3 crypto_funding_spread_monitor.py --exchanges binance,aster,okx,bybit,bitget --symbols ALL --alerts
```

扫描全部交易所返回的 USDT/USDC 永续合约，并只显示较大的差异：

```bash
python3 crypto_funding_spread_monitor.py --symbols ALL --alerts --min-spread-bps 5 --min-funding-bps 1 --top 30
```

## 资金费结算间隔和收益估算

脚本默认使用常见结算间隔估算资金费收益：

| 交易所 | 默认间隔 |
| --- | --- |
| Aster | 1 小时 |
| Hyperliquid | 1 小时 |
| Binance / OKX / Gate.io / Bybit / Bitget | 8 小时 |

不同币种或交易所可能临时调整资金费结算间隔。你可以手动覆盖，例如把币安按 4 小时、Aster 按 1 小时估算：

```bash
python3 crypto_funding_spread_monitor.py --symbols ALL --alerts --funding-horizon-hours 4 --funding-intervals aster=1,binance=4
```

## 发送警报到飞书或企业微信

可以。脚本支持把每条新增警报发到**飞书自定义机器人**或**企业微信/企微群机器人**。建议把 webhook URL 放到环境变量里，避免出现在 shell 历史或日志中。

### 飞书

```bash
export FEISHU_WEBHOOK_URL='https://open.feishu.cn/open-apis/bot/v2/hook/你的-token'
python3 crypto_funding_spread_monitor.py --symbols ALL --alerts --webhook-type feishu --interval 5
```

如果飞书机器人开启了“签名校验”，再传入 secret：

```bash
export FEISHU_WEBHOOK_URL='https://open.feishu.cn/open-apis/bot/v2/hook/你的-token'
python3 crypto_funding_spread_monitor.py --symbols ALL --alerts --webhook-type feishu --webhook-secret '你的-sign-secret'
```

### 企业微信 / 企微

```bash
export WECOM_WEBHOOK_URL='https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=你的-key'
python3 crypto_funding_spread_monitor.py --symbols ALL --alerts --webhook-type wecom --interval 5
```

也可以直接传 URL，但不推荐在共享机器上这样做：

```bash
python3 crypto_funding_spread_monitor.py --symbols ALL --alerts --webhook-type wecom --webhook-url 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=你的-key'
```

Webhook 只发送本轮新增警报；默认去重，所以同一个“警报类型 + 币种 + 做多交易所 + 做空交易所”不会每 5 秒重复刷屏。需要每轮重复推送时加 `--repeat-alerts`。

## 输出 JSON，接入告警系统

```bash
python3 crypto_funding_spread_monitor.py --symbols BTCUSDT,ETHUSDT --alerts --json --once
```

JSON 会包含：

- `rows`：表格数据。
- `alerts`：本轮新增警报，包括 `message`、`long_exchange`、`short_exchange`、`price_spread_pct`、`funding_income_pct`、`estimated_total_pct`。
- `errors`：交易所请求错误，便于监控 API 或网络问题。
- `webhook_errors`：飞书/企微推送失败时的错误信息。

## 字段说明

| 字段 | 含义 |
| --- | --- |
| `price bps` | 做空价 / 做多价 - 1，单位 bps（1 bps = 0.01%）。 |
| `long price` / `short price` | 价差方向：价格低的交易所做多，价格高的交易所做空。优先使用 mark price，其次 index price，再其次 bid/ask 中间价。 |
| `funding bps` | 资金费方向：做空端资金费率 - 做多端资金费率，单位 bps。 |
| `long funding` / `short funding` | 资金费方向：资金费率最低处做多，资金费率最高处做空。正值通常表示多头付空头；负值通常表示空头付多头。 |
| `venues` | 当前币种成功返回数据的交易所数量。 |

## 数据源备注

- Binance 和 Aster 使用 Binance 风格的 `premiumIndex` 公共接口。
- Hyperliquid 使用 `info` 公共接口的 `metaAndAssetCtxs`。
- OKX 的 tick/mark/funding 分散在多个公共接口中；脚本会并发补齐 funding rate。
- Gate.io、Bybit、Bitget 使用各自 futures/swap ticker 公共接口。
- Hyperliquid 主要以 USDC 计价；脚本会把 `BTCUSDC` 这类符号规范化成 `BTCUSDT` 以便跨稳定币比较。
