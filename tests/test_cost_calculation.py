import unittest
from src.paper_tracker import TOTAL_COST_RATE, COMMISSION_BPS, STAMP_TAX_BPS, SLIPPAGE_BPS

class TestCostCalculation(unittest.TestCase):
    def test_total_cost_rate(self):
        expected = (COMMISSION_BPS * 2 + STAMP_TAX_BPS + SLIPPAGE_BPS) / 10000.0
        self.assertAlmostEqual(TOTAL_COST_RATE, expected)

if __name__ == '__main__':
    unittest.main()
