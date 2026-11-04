"""用真实接口返回值（tests/fixtures，2026-10 抓取）测试解析逻辑。

之前的 bug（昨收列不存在、分钟线去前缀取不到数据）都是 mock 直接返回构造好的 dict 掩盖的。
这里只 mock 网络层（_fetch_minute_raw / _fetch_hist_daily），解析逻辑全部走真实代码和真实数据格式。
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
FIX = Path(__file__).resolve().parent / "fixtures"
MINUTE_FILE = FIX / "sina_minute_sz000001.csv"
HIST_FILE = FIX / "em_hist_000001_20261013.csv"


def _minute():
    return pd.read_csv(MINUTE_FILE)


class TestSinaMinute(unittest.TestCase):
    def setUp(self):
        from src import paper_tracker as pt
        self.pt = pt
        pt._MINUTE_CACHE.clear()

    def test_buy_window_skips_first_bar(self):
        """买入窗口必须是 09:32–09:36，不含混入竞价成交的 09:31 首根"""
        with patch.object(self.pt, "_fetch_minute_raw", return_value=_minute()):
            w = self.pt._get_buy_window_df("sz000001", "20261013")
        self.assertEqual(list(w["_hm"]), ["09:32", "09:33", "09:34", "09:35", "09:36"])

    def test_first_bar_contains_auction(self):
        """记录接口事实：首根 open == 日线开盘价(竞价价)，量明显大于第二根"""
        with patch.object(self.pt, "_fetch_minute_raw", return_value=_minute()):
            df = self.pt._get_minute_df("sz000001")
        day = df[df["_date"] == "20261013"]
        self.assertEqual(day["_hm"].iloc[0], "09:31")
        self.assertGreater(day["volume"].iloc[0], day["volume"].iloc[1])

    def test_vwap_amount_over_volume(self):
        with patch.object(self.pt, "_fetch_minute_raw", return_value=_minute()):
            w = self.pt._get_buy_window_df("sz000001", "20261013")
        vwap = self.pt._vwap_of(w)
        self.assertAlmostEqual(vwap, w["amount"].sum() / w["volume"].sum(), places=6)
        # 落在窗口高低价之间 → 证明 volume 单位是股，amount/volume 口径正确
        self.assertTrue(w["low"].min() <= vwap <= w["high"].max())
        day_open = _minute().query("day.str.startswith('2026-10-13')", engine="python")["open"].iloc[0]
        self.assertNotAlmostEqual(vwap, day_open, places=3, msg="买入价不能等于竞价开盘价")

    @unittest.skipUnless(HIST_FILE.exists(), "缺少东财日线 fixture")
    def test_bar_from_minute_matches_eastmoney(self):
        """分钟线拼出的日线必须与东财日线一致（备用源的正确性）"""
        hist = pd.read_csv(HIST_FILE).iloc[0]
        with patch.object(self.pt, "_fetch_minute_raw", return_value=_minute()):
            bar = self.pt._bar_from_minute("sz000001", "20261013")
        self.assertAlmostEqual(bar["open"], hist["开盘"], places=2)
        self.assertAlmostEqual(bar["close"], hist["收盘"], places=2)
        self.assertAlmostEqual(bar["pre_close"], round(hist["收盘"] - hist["涨跌额"], 2), places=2)

    def test_bar_from_minute_unclosed_day_is_none(self):
        m = _minute()
        ts = m["day"].astype(str)
        m = m[~(ts.str.startswith("2026-10-13") & (ts.str[11:16] > "10:00"))]
        with patch.object(self.pt, "_fetch_minute_raw", return_value=m):
            self.assertIsNone(self.pt._bar_from_minute("sz000001", "20261013"))


@unittest.skipUnless(HIST_FILE.exists(), "缺少东财日线 fixture")
class TestEastmoneyDaily(unittest.TestCase):
    def setUp(self):
        from src import paper_tracker as pt
        self.pt = pt
        pt._MINUTE_CACHE.clear()

    def test_daily_bar_parses_real_columns(self):
        hist = pd.read_csv(HIST_FILE)
        with patch.object(self.pt, "query_daily_bar", return_value=None), \
             patch.object(self.pt, "_fetch_hist_daily", return_value=hist), \
             patch.object(self.pt, "HIST_REQUEST_INTERVAL", 0):
            bar = self.pt._get_daily_bar("sz000001", "20261013")
        r = hist.iloc[0]
        self.assertEqual(bar["source"], "东财")
        self.assertAlmostEqual(bar["pre_close"], round(r["收盘"] - r["涨跌额"], 2), places=2)
        self.assertGreater(bar["pre_close"], 0)

    def test_daily_bar_falls_back_to_minute(self):
        hist = pd.read_csv(HIST_FILE).iloc[0]
        with patch.object(self.pt, "query_daily_bar", return_value=None), \
             patch.object(self.pt, "_fetch_hist_daily", side_effect=ConnectionError("RemoteDisconnected")), \
             patch.object(self.pt, "_fetch_minute_raw", return_value=_minute()), \
             patch.object(self.pt, "HIST_REQUEST_INTERVAL", 0):
            bar = self.pt._get_daily_bar("sz000001", "20261013")
        self.assertEqual(bar["source"], "分钟线")
        self.assertAlmostEqual(bar["close"], hist["收盘"], places=2)


class TestAuctionSnapshot(unittest.TestCase):
    def test_window(self):
        from src.auction_sniper import _is_auction_snapshot as f
        self.assertTrue(f("20261014092503", "20261014"))
        self.assertTrue(f("20261014092959", "20261014"))
        self.assertFalse(f("20261014092445", "20261014"), "09:25 前是虚拟撮合价")
        self.assertFalse(f("20261014093001", "20261014"), "09:30 后混入连续竞价成交")
        self.assertFalse(f("20261013092503", "20261014"), "隔日旧快照")
        self.assertFalse(f("", "20261014"))


if __name__ == "__main__":
    unittest.main()