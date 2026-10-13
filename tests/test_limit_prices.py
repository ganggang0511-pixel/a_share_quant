import unittest

def limit_prices(code: str, pre_close: float) -> dict:
    """Calculate A‑share daily limit up/down prices.
    - 主板/中小板: 10% 上下限
    - 创业板、科创板 (代码以 300 或 688 开头): 20%
    - ST 股票: 5%
    Returns dict with keys 'upper' and 'lower' rounded to 2 decimals.
    """
    rate = 0.10
    if code.startswith(('300', '688')):
        rate = 0.20
    if 'ST' in code.upper():
        rate = 0.05
    upper = round(pre_close * (1 + rate), 2)
    lower = round(pre_close * (1 - rate), 2)
    return {'upper': upper, 'lower': lower}

class TestLimitPrices(unittest.TestCase):
    def test_main_board(self):
        self.assertEqual(limit_prices('600000', 10.0), {'upper': 11.0, 'lower': 9.0})
    def test_entrepreneurial_board(self):
        self.assertEqual(limit_prices('300001', 20.0), {'upper': 24.0, 'lower': 16.0})
    def test_scitech_board(self):
        self.assertEqual(limit_prices('688888', 30.0), {'upper': 36.0, 'lower': 24.0})
    def test_st_stock(self):
        self.assertEqual(limit_prices('ST600001', 8.0), {'upper': 8.4, 'lower': 7.6})

if __name__ == '__main__':
    unittest.main()
