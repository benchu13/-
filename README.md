# Crypto Funding & Spread Monitor

一个免 API key 的命令行监控器，用于同时观察永续合约的：

- **资金费率差**：同一币种在不同交易所的 funding rate 差异。
- **价格价差**：同一币种在不同交易所的 mark/index/mid price 差异。

当前内置交易所：Binance、Aster、Hyperliquid、OKX、Gate.io、Bybit、Bitget（也接受 `byget` 作为 Bitget 别名）。

> 仅使用公开行情接口；结果是监控和研究信号，不是交易建议。交易前请自行确认盘口深度、手续费、资金费结算时间、提现/划转可用性和地区限制。

## 快速开始

```bash
python3 crypto_funding_spread_monitor.py --once
```

监控指定币种：

```bash
python3 crypto_funding_spread_monitor.py --symbols BTCUSDT,ETHUSDT,SOLUSDT --interval 15
```

扫描全部交易所返回的 USDT/USDC 永续合约，并只显示较大的差异：

```bash
python3 crypto_funding_spread_monitor.py --symbols ALL --min-spread-bps 5 --min-funding-bps 1 --top 30 --once
```

输出 JSON，方便接入告警或后续程序：

```bash
python3 crypto_funding_spread_monitor.py --symbols BTCUSDT,ETHUSDT --json --once
```

## 字段说明

| 字段 | 含义 |
| --- | --- |
| `price bps` | 最高可比价格 / 最低可比价格 - 1，单位 bps（1 bps = 0.01%）。 |
| `low price` / `high price` | 价格最低/最高的交易所和价格。优先使用 mark price，其次 index price，再其次 bid/ask 中间价。 |
| `funding bps` | 最高资金费率 - 最低资金费率，单位 bps。 |
| `low funding` / `high funding` | 资金费率最低/最高的交易所和费率。正值通常表示多头付空头；负值通常表示空头付多头。 |
| `venues` | 当前币种成功返回数据的交易所数量。 |

## 常见用法

### 只看某几个交易所

```bash
python3 crypto_funding_spread_monitor.py --exchanges binance,okx,bybit,bitget --symbols BTCUSDT,ETHUSDT --once
```

### 做轮询监控

```bash
python3 crypto_funding_spread_monitor.py --symbols ALL --interval 30 --min-spread-bps 3 --min-funding-bps 0.5
```

### 接入告警系统

建议使用 `--json --once` 由 cron、systemd timer 或自己的调度器定时执行，然后按 `price_spread_bps`、`funding_spread_bps` 做阈值告警。

## 数据源备注

- Binance 和 Aster 使用 Binance 风格的 `premiumIndex` 公共接口。
- Hyperliquid 使用 `info` 公共接口的 `metaAndAssetCtxs`。
- OKX 的 tick/mark/funding 分散在多个公共接口中；脚本会并发补齐 funding rate。
- Gate.io、Bybit、Bitget 使用各自 futures/swap ticker 公共接口。
- Hyperliquid 主要以 USDC 计价；脚本会把 `BTCUSDC` 这类符号规范化成 `BTCUSDT` 以便跨稳定币比较。
