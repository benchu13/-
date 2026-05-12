import unittest

from crypto_funding_spread_monitor import (
    MarketSnapshot,
    build_alerts,
    funding_income_pct,
    normalize_symbol,
    parse_funding_intervals,
    spread_rows,
)


class MonitorTests(unittest.TestCase):
    def test_normalize_common_perp_symbols(self):
        cases = {
            "BTC-USDT-SWAP": "BTCUSDT",
            "ETH_USDT": "ETHUSDT",
            "SOLUSDC": "SOLUSDT",
            "XRPUSDT_UMCBL": "XRPUSDT",
        }
        for raw, expected in cases.items():
            self.assertEqual(normalize_symbol(raw), expected)

    def test_spread_rows_calculates_price_and_funding_spreads(self):
        rows = spread_rows(
            [
                MarketSnapshot("binance", "BTCUSDT", funding_rate=0.0001, mark_price=100),
                MarketSnapshot("okx", "BTCUSDT", funding_rate=-0.0002, mark_price=101),
                MarketSnapshot("bybit", "ETHUSDT", funding_rate=0.0001, mark_price=200),
            ],
            min_spread_bps=0,
            min_funding_bps=0,
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["symbol"], "BTCUSDT")
        self.assertAlmostEqual(row["price_spread_bps"], 100)
        self.assertAlmostEqual(row["funding_spread_bps"], 3)
        self.assertEqual(row["price_long_exchange"], "binance")
        self.assertEqual(row["funding_long_exchange"], "okx")
        # Backward-compatible field names remain available for JSON consumers.
        self.assertEqual(row["price_low_exchange"], "binance")
        self.assertEqual(row["funding_low_exchange"], "okx")

    def test_funding_income_scales_by_exchange_intervals(self):
        intervals = parse_funding_intervals("aster=1,binance=4")
        income = funding_income_pct(
            MarketSnapshot("aster", "BULLAUSDT", funding_rate=-0.02, mark_price=1),
            MarketSnapshot("binance", "BULLAUSDT", funding_rate=-0.02, mark_price=1.006),
            intervals,
            horizon_hours=4,
        )
        self.assertAlmostEqual(income, 6.0)

    def test_build_alerts_explains_operation_and_estimated_return(self):
        snapshots = [
            MarketSnapshot("aster", "BULLAUSDT", funding_rate=-0.02, mark_price=1),
            MarketSnapshot("binance", "BULLAUSDT", funding_rate=-0.02, mark_price=1.006),
            MarketSnapshot("okx", "BULLAUSDT", funding_rate=0.001, mark_price=1.001),
        ]
        rows = spread_rows(snapshots, min_spread_bps=0, min_funding_bps=0)
        alerts = build_alerts(rows, snapshots, parse_funding_intervals("aster=1,binance=4"), horizon_hours=4, top=5)
        price_alert = next(alert for alert in alerts if alert.kind == "price_spread_top")
        self.assertEqual(price_alert.long_exchange, "aster")
        self.assertEqual(price_alert.short_exchange, "binance")
        self.assertAlmostEqual(price_alert.price_spread_pct, 0.6)
        self.assertAlmostEqual(price_alert.funding_income_pct, 6.0)
        self.assertIn("在 #Aster 做多", price_alert.message)
        self.assertIn("在 #币安 做空", price_alert.message)
        self.assertIn("合计毛收益约 6.6000%", price_alert.message)


if __name__ == "__main__":
    unittest.main()
