import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch, MagicMock
import pandas as pd

from src import local_db
from src import watch_pool_builder as wpb
from src import paper_tracker as pt
from src import auction_sniper as asp


class TestLocalDbModule(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "test_astock.db")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_safe_defaults_when_db_missing(self):
        """测试数据库文件不存在时所有函数返回安全默认值"""
        with patch.object(local_db, "_DB_PATH", os.path.join(self.temp_dir.name, "non_existent.db")):
            self.assertEqual(local_db.query_avg_amount_wan("000001"), 0.0)
            self.assertEqual(local_db.query_daily_stats("000001"), (None, None))
            self.assertIsNone(local_db.query_daily_bar("000001", "20261103"))
            self.assertIsNone(local_db.query_spot_snapshot(500))

    def test_estimate_avg_amount_wan(self):
        """测试市值反推日均成交额终极兜底"""
        self.assertEqual(local_db.estimate_avg_amount_wan(0.0), 0.0)
        # 100亿市值 (1e10元), 换手率1.0% -> 1亿元成交额 = 10000万元
        self.assertEqual(local_db.estimate_avg_amount_wan(1e10, turnover_pct=1.0), 10000.0)

    def test_query_with_sqlite_db(self):
        """测试创建测试 SQLite 数据库后的各项查询逻辑"""
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE daily_quote (
                trade_date TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT,
                open REAL, high REAL, low REAL, close REAL,
                pre_close REAL, volume REAL, amount REAL,
                change REAL, pct_change REAL,
                snapshot_time TEXT,
                PRIMARY KEY (trade_date, code)
            )
        """)
        cur.execute("""
            CREATE TABLE daily_history (
                trade_date TEXT NOT NULL,
                code TEXT NOT NULL,
                open REAL, high REAL, low REAL, close REAL,
                volume REAL, amount REAL, turnover REAL,
                PRIMARY KEY (trade_date, code)
            )
        """)

        # 插入 25 天行情数据 (code 000001)
        # 第 0 天 close = 10.0, 第 20 天 close = 12.0
        for i in range(25):
            d_str = f"2026-10-{i+1:02d}"
            c_val = 12.0 if i == 24 else (10.0 if i == 4 else 11.0)
            cur.execute("""
                INSERT INTO daily_quote (trade_date, code, name, open, high, low, close, pre_close, volume, amount)
                VALUES (?, '000001', '平安银行', 10.0, 12.5, 9.8, ?, 10.0, 1000000, 200000000)
            """, (d_str, c_val))
            cur.execute("""
                INSERT INTO daily_history (trade_date, code, open, high, low, close, volume, amount, turnover)
                VALUES (?, '000001', 10.0, 12.5, 9.8, ?, 1000000, 200000000, 0.035)
            """, (d_str, c_val))
        conn.commit()
        conn.close()

        with patch.object(local_db, "_DB_PATH", self.db_path):
            # 1. 均额查询 (2亿/天 = 20000万元)
            avg_wan = local_db.query_avg_amount_wan("000001", signal_date="20261025", n=5)
            self.assertEqual(avg_wan, 20000.0)

            # 2. 动量与换手率查询
            mom, to = local_db.query_daily_stats("000001", days=25)
            self.assertIsNotNone(mom)
            self.assertIsNotNone(to)
            self.assertAlmostEqual(to, 3.5, places=2)

            # 3. 日线 Bar 查询
            bar = local_db.query_daily_bar("000001", "20261025")
            self.assertIsNotNone(bar)
            self.assertEqual(bar["open"], 10.0)
            self.assertEqual(bar["close"], 12.0)
            self.assertEqual(bar["source"], "本地库")

            # 4. 全市场快照查询
            snap = local_db.query_spot_snapshot(10)
            self.assertIsNotNone(snap)
            self.assertEqual(len(snap), 1)
            self.assertEqual(snap.iloc[0]["代码"], "000001")


class TestStabilityAndEmptyPoolDefense(unittest.TestCase):
    def test_get_universe_empty_returns_dataframe(self):
        """测试在所有行情源均不可用时，get_universe 能够安全返回空表而不报错"""
        with patch.object(wpb, "_fetch_spot", return_value=pd.DataFrame()):
            df = wpb.get_universe()
            self.assertTrue(df.empty)
            self.assertIn("代码", df.columns)
            self.assertIn("流通市值", df.columns)

    def test_apply_daily_filters_empty(self):
        """测试 apply_daily_filters 处理空 DataFrame 不会抛出异常"""
        res = wpb.apply_daily_filters(pd.DataFrame())
        self.assertTrue(res.empty)

    def test_main_empty_candidates_exits_cleanly(self):
        """测试当所有候选标的被过滤或获取失败时，main() 正常退出而不抛 KeyError: '状态'"""
        with patch.object(wpb, "get_universe", return_value=pd.DataFrame(columns=["代码", "名称", "最新价", "当日涨幅", "流通市值"])):
            # 应该优雅退出，不抛出异常
            wpb.main()

    def test_paper_tracker_get_daily_bar_prefers_local_db(self):
        """测试 paper_tracker 优先从 local_db 毫秒级读取，命中时不发起外网调用"""
        fake_bar = {
            "open": 10.0, "close": 10.5, "high": 10.8, "low": 9.9, "pre_close": 10.0, "source": "本地库"
        }
        with patch("src.paper_tracker.query_daily_bar", return_value=fake_bar), \
             patch("src.paper_tracker._fetch_hist_daily") as mock_fetch:
            bar = pt._get_daily_bar("sz000001", "20261014")
            self.assertEqual(bar, fake_bar)
            mock_fetch.assert_not_called()

    def test_auction_sniper_uses_local_db_fallback(self):
        """测试 auction_sniper 当 5日均额 缺失时优先使用本地 DB 均额"""
        watch_df = pd.DataFrame([{
            "代码": "000001",
            "名称": "平安银行",
            "评分": 85,
            "POC上沿": 10.0,
            "流通市值": 1e10,
            # "5日均额(万)" 故意缺失 (0.0)
            "5日均额(万)": 0.0,
        }])
        from datetime import datetime
        today_str = datetime.now().strftime("%Y%m%d")
        quotes = {
            "sz000001": {
                "name": "平安银行",
                "open_price": 10.2,
                "pre_close": 10.0,
                "auction_amount": 200.0,
                "quote_time": f"{today_str}092530",
            }
        }
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pandas.read_csv", return_value=watch_df), \
             patch("src.raw_archive.archive_auction_snapshot", return_value="dummy_snap.json"), \
             patch.object(asp, "get_realtime_tx_quotes", return_value=quotes), \
             patch("src.auction_sniper.query_avg_amount_wan", return_value=10000.0) as mock_query:
            df = asp.evaluate_auction_pool("dummy_pool.csv")
            self.assertEqual(len(df), 1)
            mock_query.assert_called_once()
            # ratio = 200 / 10000 = 2% (达标) -> 得分 100
            self.assertEqual(df.iloc[0]["竞价得分"], 100)


if __name__ == "__main__":
    unittest.main()
