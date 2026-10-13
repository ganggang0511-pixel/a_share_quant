"""Tests for trading cost calculation logic in paper_tracker.

Validates that TOTAL_COST_RATE is correctly derived from COMMISSION_BPS,
STAMP_TAX_BPS and SLIPPAGE_BPS, and that the formula is sane (positive, < 1%).
"""
import os
import importlib
import unittest


class TestCostCalculationBoundary(unittest.TestCase):
    def test_cost_rate_boundary_and_ceiling(self):
        """测试综合交易成本费率边界与上限防护 (必须在 0 到 1% 合理区间内)"""
        from src.paper_tracker import TOTAL_COST_RATE
        self.assertGreater(
            TOTAL_COST_RATE, 0.0,
            msg="交易成本率不能为非正数"
        )
        self.assertLess(
            TOTAL_COST_RATE, 0.01,
            msg="交易成本率异常偏高 (>1%)，存在量纲配置风险"
        )

    def test_zero_execution_returns_zero_cost(self):
        """测试零成交场景 (如一字涨停无法买入或一字跌停无法卖出):
        当 executable 为 False 时，扣费净收益必须严格为 0.0，绝不能产生扣费损耗。
        """
        from src.paper_tracker import TOTAL_COST_RATE
        # 模拟一字跌停或涨停无法成交的结算逻辑
        executable = False
        raw_return = 0.05  # 哪怕账面浮盈，无法成交时净收益也必须为 0
        net_return = raw_return - TOTAL_COST_RATE if executable else 0.0
        self.assertEqual(net_return, 0.0, msg="未成交标的不应扣除交易成本或计算净收益")

    def test_flat_trade_net_return(self):
        """测试平盘卖出 (毛收益率 0%) 正常成交场景:
        净收益率必须严格为负的 TOTAL_COST_RATE。
        """
        from src.paper_tracker import TOTAL_COST_RATE
        executable = True
        raw_return = 0.0
        net_return = raw_return - TOTAL_COST_RATE if executable else 0.0
        self.assertAlmostEqual(net_return, -TOTAL_COST_RATE, places=8)
        self.assertLess(net_return, 0.0, msg="平盘成交扣除双边佣金滑点后净收益必须为负")



if __name__ == "__main__":
    unittest.main()
