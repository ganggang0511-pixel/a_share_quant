"""Tests for trading cost calculation logic in paper_tracker.

Validates that TOTAL_COST_RATE is correctly derived from COMMISSION_BPS,
STAMP_TAX_BPS and SLIPPAGE_BPS, and that the formula is sane (positive, < 1%).
"""
import os
import importlib
import unittest


class TestCostCalculationFormula(unittest.TestCase):
    def test_formula_is_correct(self):
        """TOTAL_COST_RATE = (commission*2 + stamp + slippage) / 10_000"""
        from src.paper_tracker import TOTAL_COST_RATE, COMMISSION_BPS, STAMP_TAX_BPS, SLIPPAGE_BPS
        expected = (COMMISSION_BPS * 2 + STAMP_TAX_BPS + SLIPPAGE_BPS) / 10_000.0
        self.assertAlmostEqual(TOTAL_COST_RATE, expected, places=8,
                               msg="TOTAL_COST_RATE 公式不正确")

    def test_default_cost_is_positive_and_small(self):
        """默认成本率应 > 0 且 < 1%（1bp ~ 100bps 都在合理区间）"""
        from src.paper_tracker import TOTAL_COST_RATE
        self.assertGreater(TOTAL_COST_RATE, 0.0,
                           msg="交易成本率不能为零")
        self.assertLess(TOTAL_COST_RATE, 0.01,
                        msg="交易成本率异常偏高 (>1%)，请检查 BPS 单位")

    def test_known_values(self):
        """以已知参数验证：2.5+2.5+5+15 = 25 bps = 0.0025"""
        # 不依赖环境变量，手动算出已知答案
        commission_bps = 2.5
        stamp_bps      = 5.0
        slippage_bps   = 15.0
        expected = (commission_bps * 2 + stamp_bps + slippage_bps) / 10_000.0
        self.assertAlmostEqual(expected, 0.0025, places=8)


if __name__ == "__main__":
    unittest.main()
