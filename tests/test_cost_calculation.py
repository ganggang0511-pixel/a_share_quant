"""Tests for trading cost calculation in paper_tracker.

All tests import real symbols from src.paper_tracker so they exercise
the production code, not a locally-defined copy of the formula.
"""
import sys
from pathlib import Path

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

import unittest
from unittest.mock import patch, MagicMock
import pandas as pd


class TestCostCalculationBoundary(unittest.TestCase):
    def test_cost_rate_boundary_and_ceiling(self):
        """综合交易成本费率必须在 (0, 1%) 合理区间内"""
        from src.paper_tracker import TOTAL_COST_RATE
        self.assertGreater(TOTAL_COST_RATE, 0.0, msg="交易成本率不能为非正数")
        self.assertLess(TOTAL_COST_RATE, 0.01, msg="交易成本率异常偏高 (>1%)，存在量纲配置风险")

    def test_limit_down_execution_status_and_loss(self):
        """T+1日一字跌停无法卖出时，状态应正确标记为无法卖出，并真实计算跌停账面亏损。"""
        from src.paper_tracker import evaluate_day_settlement, TOTAL_COST_RATE

        sniper_df = pd.DataFrame([{"代码": "600000", "名称": "工商银行", "竞价得分": 80, "数据有效": True}])

        # T 日买入窗口分钟线：正常成交，买入价 10.0
        window_df = pd.DataFrame({
            "close": [10.0],
            "volume": [1000],
            "low": [9.9]
        })

        # T 日日线 (bar_t): pre_close=9.8, close=10.0
        bar_t = {"open": 10.0, "close": 10.0, "high": 10.2, "low": 9.9, "pre_close": 9.8}
        # T+1 日日线 (bar_t1): pre_close=10.0，跌停价=9.0，open=high=low=9.0 → T+1 一字跌停无法卖出
        down_price = 9.0
        bar_t1 = {"open": down_price, "close": down_price,
                  "high": down_price, "low": down_price,
                  "pre_close": 10.0}

        with patch("src.paper_tracker._get_prev_trading_day", return_value="20261011"), \
             patch("src.paper_tracker._get_next_trading_day", return_value="20261013"), \
             patch("src.paper_tracker.TRADE_DIR") as mock_trade_dir, \
             patch("src.paper_tracker.LEDGER_PATH") as mock_ledger, \
             patch("src.paper_tracker.pd.read_csv", return_value=sniper_df), \
             patch("src.paper_tracker._get_buy_window_df", return_value=window_df), \
             patch("src.paper_tracker._vwap_of", return_value=10.0), \
             patch("src.paper_tracker._get_daily_bar", side_effect=[bar_t, bar_t1]):

            mock_file = MagicMock()
            mock_file.exists.return_value = True
            mock_trade_dir.__truediv__.return_value = mock_file
            mock_ledger.exists.return_value = False

            result = evaluate_day_settlement(trade_date="20261012")

        self.assertFalse(result.empty, "结算结果不应为空")
        row = result.iloc[0]
        self.assertEqual(row["可成交状态"], "T+1一字跌停无法卖出")
        self.assertEqual(row["胜负"], "亏损")
        self.assertLess(row["扣费净收益率%"], -9.0, msg="一字跌停无法卖出时应如实体现跌停账面亏损")

    def test_limit_up_sell_executable_and_profitable(self):
        """T+1日一字涨停时，多头随时可向买盘获利卖出，应标记为可成交并享有涨停收益。"""
        from src.paper_tracker import evaluate_day_settlement, TOTAL_COST_RATE

        sniper_df = pd.DataFrame([{"代码": "600000", "名称": "工商银行", "竞价得分": 80, "数据有效": True}])

        window_df = pd.DataFrame({"close": [10.0], "volume": [1000], "low": [9.9]})
        bar_t = {"open": 10.0, "close": 10.0, "high": 10.2, "low": 9.9, "pre_close": 9.8}
        # T+1 一字涨停：11.0
        up_price = 11.0
        bar_t1 = {"open": up_price, "close": up_price,
                  "high": up_price, "low": up_price,
                  "pre_close": 10.0}

        with patch("src.paper_tracker._get_prev_trading_day", return_value="20261011"), \
             patch("src.paper_tracker._get_next_trading_day", return_value="20261013"), \
             patch("src.paper_tracker.TRADE_DIR") as mock_trade_dir, \
             patch("src.paper_tracker.LEDGER_PATH") as mock_ledger, \
             patch("src.paper_tracker.pd.read_csv", return_value=sniper_df), \
             patch("src.paper_tracker._get_buy_window_df", return_value=window_df), \
             patch("src.paper_tracker._vwap_of", return_value=10.0), \
             patch("src.paper_tracker._get_daily_bar", side_effect=[bar_t, bar_t1]):

            mock_file = MagicMock()
            mock_file.exists.return_value = True
            mock_trade_dir.__truediv__.return_value = mock_file
            mock_ledger.exists.return_value = False

            result = evaluate_day_settlement(trade_date="20261012")

        self.assertFalse(result.empty)
        row = result.iloc[0]
        self.assertEqual(row["可成交状态"], "可成交(一字涨停)")
        self.assertEqual(row["胜负"], "盈利")
        self.assertGreater(row["扣费净收益率%"], 9.0)

    def test_flat_trade_net_return(self):
        """平盘卖出（毛收益率 0%）正常成交时，扣费净收益率必须等于 -TOTAL_COST_RATE*100。"""
        from src.paper_tracker import evaluate_day_settlement, TOTAL_COST_RATE

        sniper_df = pd.DataFrame([{"代码": "600000", "名称": "工商银行", "竞价得分": 80, "数据有效": True}])
        price = 10.0
        window_df = pd.DataFrame({
            "close": [price],
            "volume": [1000],
            "low": [price - 0.2]
        })
        bar_t = {"open": price, "close": price, "high": price + 0.5,
                 "low": price - 0.3, "pre_close": 9.5}
        bar_t1 = {"open": price + 0.1, "close": price,
                  "high": price + 0.5, "low": price - 0.3,
                  "pre_close": price}

        with patch("src.paper_tracker._get_prev_trading_day", return_value="20261011"), \
             patch("src.paper_tracker._get_next_trading_day", return_value="20261013"), \
             patch("src.paper_tracker.TRADE_DIR") as mock_trade_dir, \
             patch("src.paper_tracker.LEDGER_PATH") as mock_ledger, \
             patch("src.paper_tracker.pd.read_csv", return_value=sniper_df), \
             patch("src.paper_tracker._get_buy_window_df", return_value=window_df), \
             patch("src.paper_tracker._vwap_of", return_value=price), \
             patch("src.paper_tracker._get_daily_bar", side_effect=[bar_t, bar_t1]):

            mock_file = MagicMock()
            mock_file.exists.return_value = True
            mock_trade_dir.__truediv__.return_value = mock_file
            mock_ledger.exists.return_value = False

            result = evaluate_day_settlement(trade_date="20261012")

        self.assertFalse(result.empty)
        row = result.iloc[0]
        self.assertEqual(row["可成交状态"], "可成交")
        expected_net_pct = round(-TOTAL_COST_RATE * 100, 2)
        self.assertAlmostEqual(row["扣费净收益率%"], expected_net_pct, places=2)
        self.assertLess(row["扣费净收益率%"], 0.0)

    def test_buy_window_limit_up_skipped(self):
        """测试 T 日 09:30-09:35 窗口内一字涨停无法买入时跳过"""
        from src.paper_tracker import evaluate_day_settlement

        sniper_df = pd.DataFrame([{"代码": "600000", "名称": "工商银行", "竞价得分": 80, "数据有效": True}])
        window_df = pd.DataFrame({
            "close": [11.0],
            "volume": [1000],
            "low": [11.0]
        })
        bar_t = {"open": 11.0, "close": 11.0, "high": 11.0, "low": 11.0, "pre_close": 10.0}

        with patch("src.paper_tracker._get_prev_trading_day", return_value="20261011"), \
             patch("src.paper_tracker._get_next_trading_day", return_value="20261013"), \
             patch("src.paper_tracker.TRADE_DIR") as mock_trade_dir, \
             patch("src.paper_tracker.LEDGER_PATH") as mock_ledger, \
             patch("src.paper_tracker.pd.read_csv", return_value=sniper_df), \
             patch("src.paper_tracker._get_buy_window_df", return_value=window_df), \
             patch("src.paper_tracker._vwap_of", return_value=11.0), \
             patch("src.paper_tracker._get_daily_bar", return_value=bar_t):

            mock_file = MagicMock()
            mock_file.exists.return_value = True
            mock_trade_dir.__truediv__.return_value = mock_file
            mock_ledger.exists.return_value = False

            result = evaluate_day_settlement(trade_date="20261012")

        self.assertEqual(len(result), 1, "跳过的票也应写入账本")
        self.assertEqual(result.iloc[0]["可成交状态"], "跳过:T日涨停买不进")
        self.assertEqual(result.iloc[0]["胜负"], "未成交")


if __name__ == "__main__":
    unittest.main()
