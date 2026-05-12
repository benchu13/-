#!/usr/bin/env python3
"""Monitor crypto perpetual funding rates and cross-exchange price spreads.

Supported venues: Binance, Aster, Hyperliquid, OKX, Gate.io, Bybit, and Bitget.
All integrations use public market-data endpoints and require no API keys.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import datetime as dt
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from typing import Any, Callable, Iterable

USER_AGENT = "crypto-funding-spread-monitor/0.1 (+public market data)"
DEFAULT_EXCHANGES = ("binance", "aster", "hyperliquid", "okx", "gate", "bybit", "bitget")
DEFAULT_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")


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
        snap = MarketSnapshot(
            exchange="gate",
            symbol=normalize_symbol(row.get("contract", "")),
            funding_rate=parse_float(row.get("funding_rate")),
            mark_price=parse_float(row.get("mark_price")),
            index_price=parse_float(row.get("index_price")),
            bid_price=parse_float(row.get("highest_bid")),
            ask_price=parse_float(row.get("lowest_ask")),
            next_funding_time=parse_millis(row.get("funding_next_apply")) and parse_millis(row.get("funding_next_apply")) * 1000,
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
    exchange_list = list(exchanges)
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

        if (price_spread_bps or 0) < min_spread_bps and (funding_spread_bps or 0) < min_funding_bps:
            continue

        rows.append(
            {
                "symbol": symbol,
                "price_spread_bps": price_spread_bps,
                "price_low_exchange": low_price[0].exchange if low_price[0] else None,
                "price_low": low_price[1],
                "price_high_exchange": high_price[0].exchange if high_price[0] else None,
                "price_high": high_price[1],
                "funding_spread_bps": funding_spread_bps,
                "funding_low_exchange": low_funding[0].exchange if low_funding[0] else None,
                "funding_low_bps": low_funding[1],
                "funding_high_exchange": high_funding[0].exchange if high_funding[0] else None,
                "funding_high_bps": high_funding[1],
                "venue_count": len({snap.exchange for snap in items}),
            }
        )
    return sorted(rows, key=lambda row: max(row.get("price_spread_bps") or 0, row.get("funding_spread_bps") or 0), reverse=True)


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
        "low price",
        "high price",
        "funding bps",
        "low funding",
        "high funding",
    ]
    lines = [" | ".join(headers), " | ".join("---" for _ in headers)]
    for row in rows[:top]:
        lines.append(
            " | ".join(
                [
                    row["symbol"],
                    str(row["venue_count"]),
                    fmt(row["price_spread_bps"], 2),
                    f"{row['price_low_exchange']} {fmt(row['price_low'], 6)}",
                    f"{row['price_high_exchange']} {fmt(row['price_high'], 6)}",
                    fmt(row["funding_spread_bps"], 4),
                    f"{row['funding_low_exchange']} {fmt(row['funding_low_bps'], 4)}",
                    f"{row['funding_high_exchange']} {fmt(row['funding_high_bps'], 4)}",
                ]
            )
        )
    return "\n".join(lines)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Monitor perpetual funding-rate and mark-price spreads.")
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS), help="Comma-separated symbols, e.g. BTCUSDT,ETHUSDT. Use ALL for every venue symbol.")
    parser.add_argument("--exchanges", default=",".join(DEFAULT_EXCHANGES), help="Comma-separated exchanges: binance,aster,hyperliquid,okx,gate,bybit,bitget.")
    parser.add_argument("--interval", type=float, default=30, help="Seconds between refreshes when not using --once.")
    parser.add_argument("--once", action="store_true", help="Run one collection cycle and exit.")
    parser.add_argument("--top", type=int, default=20, help="Maximum rows to print.")
    parser.add_argument("--min-spread-bps", type=float, default=0.0, help="Only show rows with at least this price spread.")
    parser.add_argument("--min-funding-bps", type=float, default=0.0, help="Only show rows with at least this funding spread.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of a Markdown table.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    exchange_names = [name.strip().lower() for name in args.exchanges.split(",") if name.strip()]
    unknown = sorted(set(exchange_names) - set(FETCHERS))
    if unknown:
        print(f"Unknown exchanges: {', '.join(unknown)}", file=sys.stderr)
        return 2

    symbols = None if args.symbols.strip().upper() == "ALL" else {normalize_symbol(s) for s in args.symbols.split(",") if s.strip()}

    while True:
        collected_at = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        snapshots, errors = collect(exchange_names, symbols)
        rows = spread_rows(snapshots, args.min_spread_bps, args.min_funding_bps)
        if args.json:
            print(json.dumps({"collected_at": collected_at, "rows": rows[: args.top], "errors": errors}, indent=2, sort_keys=True))
        else:
            print(f"\n# {collected_at} funding/price spread monitor")
            if rows:
                print(render_table(rows, args.top))
            else:
                print("No cross-venue opportunities matched the filters.")
            if errors:
                print("\nErrors:", file=sys.stderr)
                for exchange, error in sorted(errors.items()):
                    print(f"- {exchange}: {error}", file=sys.stderr)
        if args.once:
            return 0 if snapshots else 1
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
