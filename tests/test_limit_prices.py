"""Tests for the real limit_prices() function in watch_pool_builder.

The function signature is:
    limit_prices(pre_close: float, code: str, name: str) -> (float, float)
Returns (limit_up_price, limit_down_price).
"""
import sys
from pathlib import Path

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

import unittest
from src.watch_pool_builder import limit_prices


class TestLimitPrices(unittest.TestCase):
    def test_main_board_limit_up(self):
        """主板股票涨跌停为 ±10%"""
        up, down = limit_prices(10.0, "600000", "工商银行")
        self.assertAlmostEqual(up,   11.0, places=2)
        self.assertAlmostEqual(down,  9.0, places=2)

    def test_chuangyeban(self):
        """创业板 (30xxxx) 涨跌停为 ±20%"""
        up, down = limit_prices(20.0, "300001", "某创业板股")
        self.assertAlmostEqual(up,   24.0, places=2)
        self.assertAlmostEqual(down, 16.0, places=2)

    def test_kechuangban(self):
        """科创板 (688xxx) 涨跌停为 ±20%"""
        up, down = limit_prices(30.0, "688001", "某科创板股")
        self.assertAlmostEqual(up,   36.0, places=2)
        self.assertAlmostEqual(down, 24.0, places=2)

    def test_st_stock(self):
        """主板 ST 股票涨跌停为 ±5%"""
        up, down = limit_prices(8.0, "600001", "ST某股")
        self.assertAlmostEqual(up,   8.40, places=2)
        self.assertAlmostEqual(down, 7.60, places=2)

    def test_chuangye_st_stock(self):
        """创业板/科创板 ST 股票涨跌停依然为 ±20%"""
        up, down = limit_prices(10.0, "300001", "ST某创")
        self.assertAlmostEqual(up,   12.0, places=2)
        self.assertAlmostEqual(down,  8.0, places=2)

    def test_invalid_pre_close(self):
        """前收盘价 <=0 时返回 (inf, -inf)，不应崩溃"""
        up, down = limit_prices(0.0, "600000", "正常股")
        self.assertEqual(up,   float("inf"))
        self.assertEqual(down, float("-inf"))


if __name__ == "__main__":
    unittest.main()
