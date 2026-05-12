import unittest

from crypto_funding_spread_monitor import MarketSnapshot, normalize_symbol, spread_rows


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
        self.assertEqual(row["price_low_exchange"], "binance")
        self.assertEqual(row["funding_low_exchange"], "okx")


if __name__ == "__main__":
    unittest.main()
