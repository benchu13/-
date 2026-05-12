#!/usr/bin/env python3
"""Monitor crypto perpetual funding rates and cross-exchange price spreads.

Supported venues: Binance, Aster, Hyperliquid, OKX, Gate.io, Bybit, and Bitget.
All integrations use public market-data endpoints and require no API keys.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import dataclasses
import datetime as dt
import hashlib
import hmac
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from typing import Any, Callable, Iterable

USER_AGENT = "crypto-funding-spread-monitor/0.2 (+public market data)"
DEFAULT_EXCHANGES = ("binance", "aster", "hyperliquid", "okx", "gate", "bybit", "bitget")
DEFAULT_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
DEFAULT_FUNDING_HORIZON_HOURS = 4.0
DEFAULT_FUNDING_INTERVAL_HOURS = {
    "binance": 8.0,
    "aster": 1.0,
    "hyperliquid": 1.0,
    "okx": 8.0,
    "gate": 8.0,
    "bybit": 8.0,
    "bitget": 8.0,
}
EXCHANGE_LABELS = {
    "binance": "币安",
    "aster": "Aster",
    "hyperliquid": "Hyperliquid",
    "okx": "OKX",
    "gate": "Gate.io",
    "bybit": "Bybit",
    "bitget": "Bitget",
}
WEBHOOK_ENV_VARS = {
    "feishu": "FEISHU_WEBHOOK_URL",
    "wecom": "WECOM_WEBHOOK_URL",
}


@dataclasses.dataclass(frozen=True)
class MarketSnapshot:
    exchange: str
    symbol: str
    funding_rate: float | None = None
    mark_price: float | None = None
    index_price: float | None = None
    bid_price: float | None = None
    ask_price: float | None = None
    next_funding_time: int | None = None

    @property
    def comparable_price(self) -> float | None:
        return self.mark_price or self.index_price or mid_price(self.bid_price, self.ask_price)

    @property
    def funding_bps(self) -> float | None:
        return self.funding_rate * 10_000 if self.funding_rate is not None else None


@dataclasses.dataclass(frozen=True)
class Alert:
    kind: str
    symbol: str
    long_exchange: str
    short_exchange: str
    message: str
    price_spread_pct: float | None = None
    funding_income_pct: float | None = None
    estimated_total_pct: float | None = None

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.kind, self.symbol, self.long_exchange, self.short_exchange)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self) | {"key": self.key}


def parse_float(value: Any) -> float | None:
    if value in (None, "", "null"):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(result) or math.isinf(result):
        return None
    return result


def parse_millis(value: Any) -> int | None:
    if value in (None, "", "0"):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def mid_price(bid: float | None, ask: float | None) -> float | None:
    if bid is None or ask is None or bid <= 0 or ask <= 0:
        return None
    return (bid + ask) / 2


def normalize_exchange(exchange: str) -> str:
    normalized = exchange.strip().lower()
    return "bitget" if normalized == "byget" else normalized


def exchange_label(exchange: str) -> str:
    return EXCHANGE_LABELS.get(exchange, exchange)


def normalize_symbol(symbol: str) -> str:
    """Normalize venue-specific perpetual names into BASEUSDT-style symbols."""
    s = symbol.upper().strip()
    for suffix in ("-SWAP", "_UMCBL", "_PERP", "-PERP", "_USDT", "-USDT"):
        s = s.replace(suffix, "USDT" if suffix in {"-USDT", "_USDT"} else "")
    s = s.replace("/", "").replace("-", "").replace("_", "")
    if s.endswith("USDC"):
        # Hyperliquid perps settle against USDC; compare them with USDT-margined venues by base asset.
        return s[:-4] + "USDT"
    return s


def request_json(url: str, *, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 10.0) -> Any:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def wanted(snapshot: MarketSnapshot, symbols: set[str] | None) -> bool:
    return symbols is None or snapshot.symbol in symbols


def fetch_binance(symbols: set[str] | None) -> list[MarketSnapshot]:
    data = request_json("https://fapi.binance.com/fapi/v1/premiumIndex")
    rows = data if isinstance(data, list) else [data]
    snapshots = []
    for row in rows:
        snap = MarketSnapshot(
            exchange="binance",
            symbol=normalize_symbol(row.get("symbol", "")),
            funding_rate=parse_float(row.get("lastFundingRate")),
            mark_price=parse_float(row.get("markPrice")),
            index_price=parse_float(row.get("indexPrice")),
            next_funding_time=parse_millis(row.get("nextFundingTime")),
        )
        if wanted(snap, symbols):
            snapshots.append(snap)
    return snapshots


def fetch_aster(symbols: set[str] | None) -> list[MarketSnapshot]:
    data = request_json("https://fapi.asterdex.com/fapi/v1/premiumIndex")
    rows = data if isinstance(data, list) else [data]
    snapshots = []
    for row in rows:
        snap = MarketSnapshot(
            exchange="aster",
            symbol=normalize_symbol(row.get("symbol", "")),
            funding_rate=parse_float(row.get("lastFundingRate")),
            mark_price=parse_float(row.get("markPrice")),
            index_price=parse_float(row.get("indexPrice")),
            next_funding_time=parse_millis(row.get("nextFundingTime")),
        )
        if wanted(snap, symbols):
            snapshots.append(snap)
    return snapshots


def fetch_hyperliquid(symbols: set[str] | None) -> list[MarketSnapshot]:
    meta, contexts = request_json(
        "https://api.hyperliquid.xyz/info", method="POST", payload={"type": "metaAndAssetCtxs"}
    )
    universe = meta.get("universe", [])
    snapshots = []
    for asset, ctx in zip(universe, contexts):
        snap = MarketSnapshot(
            exchange="hyperliquid",
            symbol=normalize_symbol(f"{asset.get('name', '')}USDC"),
            funding_rate=parse_float(ctx.get("funding")),
            mark_price=parse_float(ctx.get("markPx")),
            index_price=parse_float(ctx.get("oraclePx")),
            bid_price=parse_float(ctx.get("bestBid")),
            ask_price=parse_float(ctx.get("bestAsk")),
        )
        if wanted(snap, symbols):
            snapshots.append(snap)
    return snapshots


def fetch_okx(symbols: set[str] | None, max_funding_requests: int = 80) -> list[MarketSnapshot]:
    ticker_data = request_json("https://www.okx.com/api/v5/market/tickers?instType=SWAP")
    mark_data = request_json("https://www.okx.com/api/v5/public/mark-price?instType=SWAP")
    marks = {row.get("instId"): row for row in mark_data.get("data", [])}
    tickers = [row for row in ticker_data.get("data", []) if row.get("instId", "").endswith("-USDT-SWAP")]
    tickers = [row for row in tickers if symbols is None or normalize_symbol(row.get("instId", "")) in symbols]

    funding_by_inst: dict[str, dict[str, Any]] = {}
    funding_targets = tickers[:max_funding_requests]

    def get_funding(inst_id: str) -> tuple[str, dict[str, Any]]:
        encoded = urllib.parse.quote(inst_id, safe="")
        result = request_json(f"https://www.okx.com/api/v5/public/funding-rate?instId={encoded}")
        rows = result.get("data", [])
        return inst_id, rows[0] if rows else {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for inst_id, row in pool.map(lambda t: get_funding(t.get("instId", "")), funding_targets):
            funding_by_inst[inst_id] = row

    snapshots = []
    for row in tickers:
        inst_id = row.get("instId", "")
        mark = marks.get(inst_id, {})
        funding = funding_by_inst.get(inst_id, {})
        snapshots.append(
            MarketSnapshot(
                exchange="okx",
                symbol=normalize_symbol(inst_id),
                funding_rate=parse_float(funding.get("fundingRate")),
                mark_price=parse_float(mark.get("markPx")),
                index_price=parse_float(funding.get("indexPx")),
                bid_price=parse_float(row.get("bidPx")),
                ask_price=parse_float(row.get("askPx")),
                next_funding_time=parse_millis(funding.get("fundingTime")),
            )
        )
    return snapshots


def fetch_gate(symbols: set[str] | None) -> list[MarketSnapshot]:
    data = request_json("https://api.gateio.ws/api/v4/futures/usdt/tickers")
    snapshots = []
    for row in data:
        next_funding_seconds = parse_millis(row.get("funding_next_apply"))
        snap = MarketSnapshot(
            exchange="gate",
            symbol=normalize_symbol(row.get("contract", "")),
            funding_rate=parse_float(row.get("funding_rate")),
            mark_price=parse_float(row.get("mark_price")),
            index_price=parse_float(row.get("index_price")),
            bid_price=parse_float(row.get("highest_bid")),
            ask_price=parse_float(row.get("lowest_ask")),
            next_funding_time=next_funding_seconds * 1000 if next_funding_seconds else None,
        )
        if wanted(snap, symbols):
            snapshots.append(snap)
    return snapshots


def fetch_bybit(symbols: set[str] | None) -> list[MarketSnapshot]:
    data = request_json("https://api.bybit.com/v5/market/tickers?category=linear")
    snapshots = []
    for row in data.get("result", {}).get("list", []):
        snap = MarketSnapshot(
            exchange="bybit",
            symbol=normalize_symbol(row.get("symbol", "")),
            funding_rate=parse_float(row.get("fundingRate")),
            mark_price=parse_float(row.get("markPrice")),
            index_price=parse_float(row.get("indexPrice")),
            bid_price=parse_float(row.get("bid1Price")),
            ask_price=parse_float(row.get("ask1Price")),
            next_funding_time=parse_millis(row.get("nextFundingTime")),
        )
        if wanted(snap, symbols):
            snapshots.append(snap)
    return snapshots


def fetch_bitget(symbols: set[str] | None) -> list[MarketSnapshot]:
    data = request_json("https://api.bitget.com/api/v2/mix/market/tickers?productType=USDT-FUTURES")
    snapshots = []
    for row in data.get("data", []):
        snap = MarketSnapshot(
            exchange="bitget",
            symbol=normalize_symbol(row.get("symbol", "")),
            funding_rate=parse_float(row.get("fundingRate")),
            mark_price=parse_float(row.get("markPrice")),
            index_price=parse_float(row.get("indexPrice")),
            bid_price=parse_float(row.get("bidPr")),
            ask_price=parse_float(row.get("askPr")),
            next_funding_time=parse_millis(row.get("nextFundingTime")),
        )
        if wanted(snap, symbols):
            snapshots.append(snap)
    return snapshots


FETCHERS: dict[str, Callable[[set[str] | None], list[MarketSnapshot]]] = {
    "binance": fetch_binance,
    "aster": fetch_aster,
    "hyperliquid": fetch_hyperliquid,
    "okx": fetch_okx,
    "gate": fetch_gate,
    "bybit": fetch_bybit,
    "bitget": fetch_bitget,
    "byget": fetch_bitget,
}


def collect(exchanges: Iterable[str], symbols: set[str] | None) -> tuple[list[MarketSnapshot], dict[str, str]]:
    exchange_list = [normalize_exchange(exchange) for exchange in exchanges]
    snapshots: list[MarketSnapshot] = []
    errors: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(exchange_list) or 1) as pool:
        future_to_exchange = {pool.submit(FETCHERS[exchange], symbols): exchange for exchange in exchange_list}
        for future in concurrent.futures.as_completed(future_to_exchange):
            exchange = future_to_exchange[future]
            try:
                snapshots.extend(future.result())
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, ValueError) as exc:
                errors[exchange] = str(exc)
    return snapshots, errors


def snapshot_index(snapshots: list[MarketSnapshot]) -> dict[tuple[str, str], MarketSnapshot]:
    return {(snapshot.symbol, snapshot.exchange): snapshot for snapshot in snapshots}


def spread_rows(snapshots: list[MarketSnapshot], min_spread_bps: float, min_funding_bps: float) -> list[dict[str, Any]]:
    grouped: dict[str, list[MarketSnapshot]] = defaultdict(list)
    for snap in snapshots:
        grouped[snap.symbol].append(snap)

    rows = []
    for symbol, items in grouped.items():
        priced = [(snap, snap.comparable_price) for snap in items if snap.comparable_price]
        funded = [(snap, snap.funding_bps) for snap in items if snap.funding_bps is not None]
        if len(priced) < 2 and len(funded) < 2:
            continue

        low_price = min(priced, key=lambda item: item[1]) if priced else (None, None)
        high_price = max(priced, key=lambda item: item[1]) if priced else (None, None)
        price_spread_bps = None
        if low_price[1] and high_price[1]:
            price_spread_bps = (high_price[1] / low_price[1] - 1) * 10_000

        low_funding = min(funded, key=lambda item: item[1]) if funded else (None, None)
        high_funding = max(funded, key=lambda item: item[1]) if funded else (None, None)
        funding_spread_bps = None
        if low_funding[1] is not None and high_funding[1] is not None:
            funding_spread_bps = high_funding[1] - low_funding[1]

        price_direction_funding_bps = None
        if low_price[0] and high_price[0] and low_price[0].funding_bps is not None and high_price[0].funding_bps is not None:
            price_direction_funding_bps = high_price[0].funding_bps - low_price[0].funding_bps

        funding_direction_price_bps = None
        if low_funding[0] and high_funding[0] and low_funding[0].comparable_price and high_funding[0].comparable_price:
            funding_direction_price_bps = (high_funding[0].comparable_price / low_funding[0].comparable_price - 1) * 10_000

        if (price_spread_bps or 0) < min_spread_bps and (funding_spread_bps or 0) < min_funding_bps:
            continue

        rows.append(
            {
                "symbol": symbol,
                "price_spread_bps": price_spread_bps,
                "price_long_exchange": low_price[0].exchange if low_price[0] else None,
                "price_long": low_price[1],
                "price_short_exchange": high_price[0].exchange if high_price[0] else None,
                "price_short": high_price[1],
                "price_direction_funding_bps": price_direction_funding_bps,
                "funding_spread_bps": funding_spread_bps,
                "funding_long_exchange": low_funding[0].exchange if low_funding[0] else None,
                "funding_long_bps": low_funding[1],
                "funding_short_exchange": high_funding[0].exchange if high_funding[0] else None,
                "funding_short_bps": high_funding[1],
                "funding_direction_price_bps": funding_direction_price_bps,
                "venue_count": len({snap.exchange for snap in items}),
                # Backward-compatible names used by the first test suite and existing JSON consumers.
                "price_low_exchange": low_price[0].exchange if low_price[0] else None,
                "price_low": low_price[1],
                "price_high_exchange": high_price[0].exchange if high_price[0] else None,
                "price_high": high_price[1],
                "funding_low_exchange": low_funding[0].exchange if low_funding[0] else None,
                "funding_low_bps": low_funding[1],
                "funding_high_exchange": high_funding[0].exchange if high_funding[0] else None,
                "funding_high_bps": high_funding[1],
            }
        )
    return sorted(rows, key=lambda row: max(row.get("price_spread_bps") or 0, row.get("funding_spread_bps") or 0), reverse=True)


def parse_funding_intervals(value: str) -> dict[str, float]:
    intervals = dict(DEFAULT_FUNDING_INTERVAL_HOURS)
    if not value.strip():
        return intervals
    for part in value.split(","):
        if not part.strip():
            continue
        if "=" not in part:
            raise ValueError(f"Invalid funding interval override '{part}'. Use exchange=hours, e.g. aster=1,binance=4.")
        exchange, hours_text = part.split("=", 1)
        normalized_exchange = normalize_exchange(exchange)
        if normalized_exchange not in DEFAULT_FUNDING_INTERVAL_HOURS:
            raise ValueError(f"Unknown funding interval exchange '{exchange}'.")
        hours = float(hours_text)
        if hours <= 0:
            raise ValueError("Funding interval hours must be greater than 0.")
        intervals[normalized_exchange] = hours
    return intervals


def funding_income_pct(
    long_snapshot: MarketSnapshot,
    short_snapshot: MarketSnapshot,
    intervals: dict[str, float],
    horizon_hours: float,
) -> float | None:
    if long_snapshot.funding_rate is None or short_snapshot.funding_rate is None:
        return None
    long_interval = intervals.get(long_snapshot.exchange, DEFAULT_FUNDING_HORIZON_HOURS)
    short_interval = intervals.get(short_snapshot.exchange, DEFAULT_FUNDING_HORIZON_HOURS)
    income_decimal = (
        -long_snapshot.funding_rate * horizon_hours / long_interval
        + short_snapshot.funding_rate * horizon_hours / short_interval
    )
    return income_decimal * 100


def top_rows(rows: list[dict[str, Any]], field: str, top: int) -> list[dict[str, Any]]:
    return sorted((row for row in rows if row.get(field) is not None), key=lambda row: row[field], reverse=True)[:top]


def build_alerts(
    rows: list[dict[str, Any]],
    snapshots: list[MarketSnapshot],
    intervals: dict[str, float],
    horizon_hours: float,
    top: int,
) -> list[Alert]:
    index = snapshot_index(snapshots)
    alerts: list[Alert] = []

    for row in top_rows(rows, "price_spread_bps", top):
        long_exchange = row.get("price_long_exchange")
        short_exchange = row.get("price_short_exchange")
        long_snapshot = index.get((row["symbol"], long_exchange))
        short_snapshot = index.get((row["symbol"], short_exchange))
        if not long_snapshot or not short_snapshot:
            continue
        funding_pct = funding_income_pct(long_snapshot, short_snapshot, intervals, horizon_hours)
        price_pct = (row["price_spread_bps"] or 0) / 100
        total_pct = price_pct + funding_pct if funding_pct is not None else price_pct
        alerts.append(
            Alert(
                kind="price_spread_top",
                symbol=row["symbol"],
                long_exchange=long_exchange,
                short_exchange=short_exchange,
                price_spread_pct=price_pct,
                funding_income_pct=funding_pct,
                estimated_total_pct=total_pct,
                message=format_alert("price_spread_top", row, long_snapshot, short_snapshot, intervals, horizon_hours, funding_pct, total_pct),
            )
        )

    funding_candidates = []
    for row in rows:
        long_exchange = row.get("funding_long_exchange")
        short_exchange = row.get("funding_short_exchange")
        long_snapshot = index.get((row["symbol"], long_exchange))
        short_snapshot = index.get((row["symbol"], short_exchange))
        if not long_snapshot or not short_snapshot:
            continue
        funding_pct = funding_income_pct(long_snapshot, short_snapshot, intervals, horizon_hours)
        if funding_pct is None:
            continue
        funding_candidates.append((funding_pct, row, long_snapshot, short_snapshot))

    for funding_pct, row, long_snapshot, short_snapshot in sorted(funding_candidates, key=lambda item: item[0], reverse=True)[:top]:
        price_pct = None
        if long_snapshot.comparable_price and short_snapshot.comparable_price:
            price_pct = (short_snapshot.comparable_price / long_snapshot.comparable_price - 1) * 100
        total_pct = funding_pct + (price_pct if price_pct and price_pct > 0 else 0)
        alerts.append(
            Alert(
                kind="funding_top",
                symbol=row["symbol"],
                long_exchange=long_snapshot.exchange,
                short_exchange=short_snapshot.exchange,
                price_spread_pct=price_pct,
                funding_income_pct=funding_pct,
                estimated_total_pct=total_pct,
                message=format_alert("funding_top", row, long_snapshot, short_snapshot, intervals, horizon_hours, funding_pct, total_pct),
            )
        )
    return alerts


def symbol_cash_tag(symbol: str) -> str:
    for suffix in ("USDT", "USDC", "USD"):
        if symbol.endswith(suffix):
            return f"${symbol[:-len(suffix)]}"
    return f"${symbol}"


def pct(value: float | None, precision: int = 4) -> str:
    return "未知" if value is None else f"{value:.{precision}f}%"


def rate_sentence(snapshot: MarketSnapshot, intervals: dict[str, float]) -> str:
    rate = pct(snapshot.funding_rate * 100 if snapshot.funding_rate is not None else None, 4)
    interval = intervals.get(snapshot.exchange, DEFAULT_FUNDING_HORIZON_HOURS)
    interval_text = f"{interval:g}小时"
    return f"{exchange_label(snapshot.exchange)} 每{interval_text} {rate}"


def format_price(value: float | None) -> str:
    return "未知" if value is None else f"{value:.8g}"


def format_alert(
    kind: str,
    row: dict[str, Any],
    long_snapshot: MarketSnapshot,
    short_snapshot: MarketSnapshot,
    intervals: dict[str, float],
    horizon_hours: float,
    funding_pct: float | None,
    total_pct: float | None,
) -> str:
    tag = symbol_cash_tag(row["symbol"])
    price_pct = None
    if long_snapshot.comparable_price and short_snapshot.comparable_price:
        price_pct = (short_snapshot.comparable_price / long_snapshot.comparable_price - 1) * 100
    headline = "巨大价差套利机会" if kind == "price_spread_top" else "巨大资金费套利机会"
    return (
        f"警报！{tag} {headline}：在 #{exchange_label(long_snapshot.exchange)} 做多，"
        f"在 #{exchange_label(short_snapshot.exchange)} 做空。当前价差 {pct(price_pct, 4)}"
        f"（{exchange_label(long_snapshot.exchange)} {format_price(long_snapshot.comparable_price)} vs "
        f"{exchange_label(short_snapshot.exchange)} {format_price(short_snapshot.comparable_price)}）。"
        f"资金费：{rate_sentence(long_snapshot, intervals)}，{rate_sentence(short_snapshot, intervals)}；"
        f"按持有 {horizon_hours:g} 小时估算，资金费收益 {pct(funding_pct, 4)}，"
        f"若价差完全收敛，理论价格收益约 {pct(price_pct if price_pct and price_pct > 0 else 0, 4)}，"
        f"合计毛收益约 {pct(total_pct, 4)}。操作：1) 两边使用同等名义本金；"
        f"2) 买低/卖高建立 delta-neutral；3) 预留保证金并检查手续费、滑点、深度、资金费结算时间；"
        f"4) 价差收敛、资金费反转或风险超限时平仓。"
    )


def filter_new_alerts(alerts: list[Alert], seen_alerts: set[tuple[str, str, str, str]], repeat_alerts: bool) -> list[Alert]:
    if repeat_alerts:
        return alerts
    new_alerts = []
    for alert in alerts:
        if alert.key in seen_alerts:
            continue
        seen_alerts.add(alert.key)
        new_alerts.append(alert)
    return new_alerts



def feishu_sign(secret: str, timestamp: int) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def build_webhook_payload(webhook_type: str, text: str, secret: str | None = None) -> dict[str, Any]:
    if webhook_type == "feishu":
        payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
        if secret:
            timestamp = int(time.time())
            payload["timestamp"] = str(timestamp)
            payload["sign"] = feishu_sign(secret, timestamp)
        return payload
    if webhook_type == "wecom":
        return {"msgtype": "text", "text": {"content": text}}
    raise ValueError(f"Unsupported webhook type '{webhook_type}'. Use feishu or wecom.")


def resolve_webhook_url(webhook_type: str | None, webhook_url: str | None) -> str | None:
    if webhook_url:
        return webhook_url
    if not webhook_type:
        return None
    env_var = WEBHOOK_ENV_VARS.get(webhook_type)
    return os.environ.get(env_var, "") if env_var else None


def send_webhook_alerts(
    alerts: list[Alert],
    webhook_type: str | None,
    webhook_url: str | None,
    webhook_secret: str | None,
) -> list[str]:
    if not alerts or not webhook_type:
        return []
    resolved_url = resolve_webhook_url(webhook_type, webhook_url)
    if not resolved_url:
        return [f"{webhook_type} webhook URL is missing. Use --webhook-url or {WEBHOOK_ENV_VARS.get(webhook_type, 'an env var')}."]

    errors = []
    for alert in alerts:
        payload = build_webhook_payload(webhook_type, alert.message, webhook_secret)
        try:
            request_json(resolved_url, method="POST", payload=payload, timeout=10.0)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            errors.append(f"{webhook_type} webhook failed for {alert.symbol}: {exc}")
    return errors


def fmt(value: Any, precision: int = 4) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{precision}f}"
    return str(value)


def render_table(rows: list[dict[str, Any]], top: int) -> str:
    headers = [
        "symbol",
        "venues",
        "price bps",
        "long price",
        "short price",
        "funding bps",
        "long funding",
        "short funding",
    ]
    lines = [" | ".join(headers), " | ".join("---" for _ in headers)]
    for row in rows[:top]:
        lines.append(
            " | ".join(
                [
                    row["symbol"],
                    str(row["venue_count"]),
                    fmt(row["price_spread_bps"], 2),
                    f"{row['price_long_exchange']} {fmt(row['price_long'], 6)}",
                    f"{row['price_short_exchange']} {fmt(row['price_short'], 6)}",
                    fmt(row["funding_spread_bps"], 4),
                    f"{row['funding_long_exchange']} {fmt(row['funding_long_bps'], 4)}",
                    f"{row['funding_short_exchange']} {fmt(row['funding_short_bps'], 4)}",
                ]
            )
        )
    return "\n".join(lines)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Realtime monitor for perpetual funding-rate and mark-price spreads.")
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS), help="Comma-separated symbols, e.g. BTCUSDT,ETHUSDT. Use ALL for every venue symbol.")
    parser.add_argument("--exchanges", default=",".join(DEFAULT_EXCHANGES), help="Comma-separated exchanges: binance,aster,hyperliquid,okx,gate,bybit,bitget.")
    parser.add_argument("--interval", type=float, default=5, help="Seconds between realtime refreshes when not using --once.")
    parser.add_argument("--once", action="store_true", help="Run one collection cycle and exit.")
    parser.add_argument("--top", type=int, default=20, help="Maximum table rows to print.")
    parser.add_argument("--min-spread-bps", type=float, default=0.0, help="Only show rows with at least this price spread.")
    parser.add_argument("--min-funding-bps", type=float, default=0.0, help="Only show rows with at least this funding spread.")
    parser.add_argument("--alerts", action="store_true", help="Emit one-time alerts for the top price-spread and funding opportunities.")
    parser.add_argument("--alert-top", type=int, default=5, help="How many top price-spread and top funding alerts to consider each cycle.")
    parser.add_argument("--webhook-type", choices=("feishu", "wecom"), help="Send emitted alerts to a Feishu or WeCom incoming robot webhook.")
    parser.add_argument("--webhook-url", help="Incoming robot webhook URL. If omitted, uses FEISHU_WEBHOOK_URL or WECOM_WEBHOOK_URL.")
    parser.add_argument("--webhook-secret", help="Optional Feishu incoming robot signing secret.")
    parser.add_argument("--repeat-alerts", action="store_true", help="Repeat the same alert every cycle instead of alerting once per symbol/direction.")
    parser.add_argument("--funding-horizon-hours", type=float, default=DEFAULT_FUNDING_HORIZON_HOURS, help="Holding horizon used for estimated funding income.")
    parser.add_argument("--funding-intervals", default="", help="Override funding intervals as exchange=hours, e.g. aster=1,binance=4,okx=8.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of Markdown tables and Chinese alert text.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    exchange_names = [normalize_exchange(name) for name in args.exchanges.split(",") if name.strip()]
    unknown = sorted(set(exchange_names) - {normalize_exchange(name) for name in FETCHERS})
    if unknown:
        print(f"Unknown exchanges: {', '.join(unknown)}", file=sys.stderr)
        return 2
    if args.funding_horizon_hours <= 0:
        print("--funding-horizon-hours must be greater than 0", file=sys.stderr)
        return 2
    try:
        funding_intervals = parse_funding_intervals(args.funding_intervals)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    symbols = None if args.symbols.strip().upper() == "ALL" else {normalize_symbol(s) for s in args.symbols.split(",") if s.strip()}
    seen_alerts: set[tuple[str, str, str, str]] = set()

    while True:
        collected_at = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        snapshots, errors = collect(exchange_names, symbols)
        rows = spread_rows(snapshots, args.min_spread_bps, args.min_funding_bps)
        alerts = build_alerts(rows, snapshots, funding_intervals, args.funding_horizon_hours, args.alert_top) if args.alerts else []
        alerts_to_emit = filter_new_alerts(alerts, seen_alerts, args.repeat_alerts)
        webhook_errors = send_webhook_alerts(alerts_to_emit, args.webhook_type, args.webhook_url, args.webhook_secret)
        if args.json:
            print(
                json.dumps(
                    {
                        "collected_at": collected_at,
                        "rows": rows[: args.top],
                        "alerts": [alert.to_dict() for alert in alerts_to_emit],
                        "errors": errors,
                        "webhook_errors": webhook_errors,
                    },
                    indent=2,
                    sort_keys=True,
                    ensure_ascii=False,
                )
            )
        else:
            print(f"\n# {collected_at} realtime funding/price spread monitor")
            if rows:
                print(render_table(rows, args.top))
            else:
                print("No cross-venue opportunities matched the filters.")
            if args.alerts:
                print("\n## Alerts")
                if alerts_to_emit:
                    for alert in alerts_to_emit:
                        print(f"- {alert.message}")
                else:
                    print("- No new top-5 alerts this cycle.")
            if webhook_errors:
                print("\nWebhook errors:", file=sys.stderr)
                for error in webhook_errors:
                    print(f"- {error}", file=sys.stderr)
            if errors:
                print("\nErrors:", file=sys.stderr)
                for exchange, error in sorted(errors.items()):
                    print(f"- {exchange}: {error}", file=sys.stderr)
        if args.once:
            return 0 if snapshots else 1
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
