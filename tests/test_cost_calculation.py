"""Tests for trading cost calculation in paper_tracker.

All tests import real symbols from src.paper_tracker so they exercise
the production code, not a locally-defined copy of the formula.
"""
import unittest
from unittest.mock import patch, MagicMock
import pandas as pd


class TestCostCalculationBoundary(unittest.TestCase):
    def test_cost_rate_boundary_and_ceiling(self):
        """综合交易成本费率必须在 (0, 1%) 合理区间内"""
        from src.paper_tracker import TOTAL_COST_RATE
        self.assertGreater(TOTAL_COST_RATE, 0.0, msg="交易成本率不能为非正数")
        self.assertLess(TOTAL_COST_RATE, 0.01, msg="交易成本率异常偏高 (>1%)，存在量纲配置风险")

    def test_zero_execution_returns_zero_cost(self):
        """T+1日一字涨停/跌停无法卖出时，evaluate_day_settlement 的扣费净收益率必须为 0.0。

        通过 mock 所有外部 I/O，驱动 evaluate_day_settlement 走到
        'is_limit_up=True -> executable=False -> net_return=0.0' 这条分支。
        """
        from src.paper_tracker import evaluate_day_settlement, TOTAL_COST_RATE

        # 构造 sniper 文件内容（包含 数据有效 列）
        sniper_df = pd.DataFrame([{"代码": "600000", "名称": "工商银行", "竞价得分": 80, "数据有效": True}])

        # T 日买入窗口分钟线：正常成交，买入价 10.0，未触及 T 日涨停（涨停价为 9.8*1.1=10.78）
        window_df = pd.DataFrame({
            "close": [10.0],
            "volume": [1000],
            "low": [9.9]
        })

        # T 日日线 (bar_t): pre_close=9.8
        bar_t = {"open": 10.0, "close": 10.5, "high": 10.8, "low": 9.9, "pre_close": 9.8}
        # T+1 日日线 (bar_t1): pre_close=10.5，涨停价=11.55，open=high=low=11.55 → T+1 一字涨停无法卖出
        pre_t1_close = round(bar_t["close"] * 1.10, 2)  # ≈ 11.55
        bar_t1 = {"open": pre_t1_close, "close": pre_t1_close,
                  "high": pre_t1_close, "low": pre_t1_close,
                  "pre_close": bar_t["close"]}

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
            mock_trade_dir.__truediv__ = lambda self, other: mock_file
            mock_ledger.exists.return_value = False

            result = evaluate_day_settlement(trade_date="20261012")

        self.assertFalse(result.empty, "结算结果不应为空")
        row = result.iloc[0]
        self.assertEqual(row["可成交状态"], "T+1一字涨停无法卖出",
                         msg="一字涨停标的应被标记为无法卖出")
        self.assertEqual(row["扣费净收益率%"], 0.0,
                         msg="无法成交时净收益率必须为 0.0，不应扣除任何费用")
        self.assertEqual(row["买入价来源"], "VWAP")
        self.assertEqual(row["T日开盘价"], 10.0)

    def test_flat_trade_net_return(self):
        """平盘卖出（毛收益率 0%）正常成交时，扣费净收益率必须等于 -TOTAL_COST_RATE*100。

        同样通过 mock 驱动 evaluate_day_settlement，令 buy_vwap == close_t1。
        """
        from src.paper_tracker import evaluate_day_settlement, TOTAL_COST_RATE

        sniper_df = pd.DataFrame([{"代码": "600000", "名称": "工商银行", "竞价得分": 80, "数据有效": True}])
        price = 10.0  # buy_vwap = close_t1 = 10.0 → 毛收益 = 0
        window_df = pd.DataFrame({
            "close": [price],
            "volume": [1000],
            "low": [price - 0.2]
        })
        bar_t = {"open": price, "close": price, "high": price + 0.5,
                 "low": price - 0.3, "pre_close": 9.5}
        # T+1 可正常买卖：high != low，open 不触及涨跌停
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
            mock_trade_dir.__truediv__ = lambda self, other: mock_file
            mock_ledger.exists.return_value = False

            result = evaluate_day_settlement(trade_date="20261012")

        self.assertFalse(result.empty)
        row = result.iloc[0]
        self.assertEqual(row["可成交状态"], "可成交")
        expected_net_pct = round(-TOTAL_COST_RATE * 100, 2)
        self.assertAlmostEqual(row["扣费净收益率%"], expected_net_pct, places=2,
                               msg="平盘成交扣除双边佣金滑点后净收益率必须等于 -TOTAL_COST_RATE*100")
        self.assertLess(row["扣费净收益率%"], 0.0, msg="平盘成交净收益率必须为负")
        self.assertEqual(row["买入价来源"], "VWAP")

    def test_buy_window_limit_up_skipped(self):
        """测试 T 日 09:30-09:35 窗口内一字涨停无法买入时跳过"""
        from src.paper_tracker import evaluate_day_settlement

        sniper_df = pd.DataFrame([{"代码": "600000", "名称": "工商银行", "竞价得分": 80, "数据有效": True}])
        # T 日前收 10.0，涨停价 11.0；窗口内最低价 11.0 -> 一字涨停无法买入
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
            mock_trade_dir.__truediv__ = lambda self, other: mock_file
            mock_ledger.exists.return_value = False

            result = evaluate_day_settlement(trade_date="20261012")

        self.assertTrue(result.empty, "T 日一字涨停无法买入时应跳过，结果为空表")


if __name__ == "__main__":
    unittest.main()
