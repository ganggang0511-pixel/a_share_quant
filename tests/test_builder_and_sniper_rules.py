import os
import unittest
from unittest.mock import patch, MagicMock
import pandas as pd
from datetime import datetime, timedelta

from src import watch_pool_builder as wpb
from src import auction_sniper as asp


class TestWatchPoolBuilderRules(unittest.TestCase):
    def test_workers_config(self):
        """测试日线与分笔并发线程数配置"""
        self.assertGreaterEqual(wpb.DAILY_WORKERS, 1)
        if os.name == "nt":
            self.assertEqual(wpb.TICK_WORKERS, 1)
        else:
            self.assertEqual(wpb.TICK_WORKERS, wpb.DAILY_WORKERS)

    def test_fetch_spot_fallback_nmc_unit(self):
        """测试 _fetch_spot 第三级兜底流通市值单位转换"""
        mock_raw = pd.DataFrame([{
            "code": "000001",
            "name": "平安银行",
            "trade": 12.5,
            "settlement": 12.0,
            "amount": 500000000,
            "nmc": 2000000.0,   # 200万万元 = 200亿元
            "mktcap": 2500000.0
        }])
        with patch("requests.Session.get", side_effect=Exception("network down")), \
             patch("akshare.stock_zh_a_spot_em", side_effect=Exception("em down")), \
             patch("akshare.stock_zh_a_spot", return_value=mock_raw):
            df = wpb._fetch_spot()
            self.assertEqual(df.iloc[0]["流通市值"], 2000000.0 * 10000)
            self.assertEqual(df.iloc[0]["代码"], "000001")

    def test_calc_hist_sweep_threshold_bounds_and_filtering(self):
        """测试历史扫货门槛剔除当日及大小盘上下限约束"""
        # 构造包含当日 20261014 及此前 6 个交易日的行情数据
        hist_data = pd.DataFrame([
            {"日期": "2026-10-07", "成交额": 100000000},  # 1亿 = 10000万
            {"日期": "2026-10-08", "成交额": 100000000},
            {"日期": "2026-10-09", "成交额": 100000000},
            {"日期": "2026-10-10", "成交额": 100000000},
            {"日期": "2026-10-13", "成交额": 100000000},
            {"日期": "2026-10-14", "成交额": 5000000000}, # 当天巨量 50亿
        ])
        with patch("src.watch_pool_builder.query_avg_amount_wan", return_value=0.0), \
             patch("akshare.stock_zh_a_hist", return_value=hist_data):
            # 小盘股 (流通市值 50亿 < 200亿)，均额 10000万，0.15‰ 为 15.0万，下界 15.0，上界 50.0
            th_small, avg_wan_small = wpb._calc_hist_sweep_threshold(
                "000001", signal_date="20261014", market_cap=5e9
            )
            self.assertEqual(avg_wan_small, 10000.0) # 剔除当日巨量后，均额应为 10000 万
            self.assertEqual(th_small, 15.0)

            # 超大成交额股票 (小盘股上限截断 50.0)
            hist_huge = hist_data.copy()
            hist_huge["成交额"] = 10000000000  # 100亿 / 天
            with patch("akshare.stock_zh_a_hist", return_value=hist_huge):
                th_huge, _ = wpb._calc_hist_sweep_threshold(
                    "000001", signal_date="20261014", market_cap=5e9
                )
                self.assertEqual(th_huge, 50.0)

            # 大盘股 (流通市值 300亿 >= 200亿)，下界 30.0，上界 100.0
            with patch("akshare.stock_zh_a_hist", return_value=hist_data):
                th_large, avg_wan_large = wpb._calc_hist_sweep_threshold(
                    "600000", signal_date="20261014", market_cap=3e10
                )
                self.assertEqual(th_large, 30.0)


class TestAuctionSniperScoringRules(unittest.TestCase):
    def test_score_requires_all_three_for_75(self):
        """测试只有 POC上方(35) + 量能达标(30) + 良性高开(35) 同时满足时才能 >= 75"""
        symbols = ["sz000001"]
        watch_df = pd.DataFrame([{
            "代码": "000001",
            "名称": "平安银行",
            "评分": 85,
            "POC上沿": 10.0,
            "流通市值": 1e10,
            "5日均额(万)": 10000.0,
        }])
        today_str = datetime.now().strftime("%Y%m%d")
        
        # 1. 全部满足：开盘 10.2 (高开 2.0% 在 [0.5, 3.8] 区间，> POC 10.0)，竞价 200万 (ratio=2% 在 [1%, 10%])
        # 期望得分：35 + 30 + 35 = 100 分
        quotes_full = {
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
             patch.object(asp, "get_realtime_tx_quotes", return_value=quotes_full):
            df_full = asp.evaluate_auction_pool("dummy_pool.csv")
            self.assertEqual(len(df_full), 1)
            self.assertEqual(df_full.iloc[0]["竞价得分"], 100)
            self.assertGreaterEqual(df_full.iloc[0]["竞价得分"], 75)

        # 2. 绕过漏洞测试：开在 POC上方(35) + 抢筹达标(30)，但严重超高开 6.0% (非良性高开)
        # 旧权重 40 + 35 = 75 会误触发买点，新权重 35 + 30 = 65 不得触发买点 (<75)
        quotes_too_high = {
            "sz000001": {
                "name": "平安银行",
                "open_price": 10.6,
                "pre_close": 10.0,
                "auction_amount": 200.0,
                "quote_time": f"{today_str}092530",
            }
        }
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pandas.read_csv", return_value=watch_df), \
             patch("src.raw_archive.archive_auction_snapshot", return_value="dummy_snap.json"), \
             patch.object(asp, "get_realtime_tx_quotes", return_value=quotes_too_high):
            df_high = asp.evaluate_auction_pool("dummy_pool.csv")
            self.assertEqual(df_high.iloc[0]["竞价得分"], 65)
            self.assertLess(df_high.iloc[0]["竞价得分"], 75)

        # 3. 巨量但落在良性高开区间 (2.0%)：虽然良性高开(35)且在POC上方(35)，但因天量导致量能不合规(amt_ok=False)，总分 70 (<75) 无法触发买点
        quotes_overheat_healthy = {
            "sz000001": {
                "name": "平安银行",
                "open_price": 10.2,
                "pre_close": 10.0,
                "auction_amount": 1500.0, # 1500 / 10000 = 15% > 10%
                "quote_time": f"{today_str}092530",
            }
        }
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pandas.read_csv", return_value=watch_df), \
             patch("src.raw_archive.archive_auction_snapshot", return_value="dummy_snap.json"), \
             patch.object(asp, "get_realtime_tx_quotes", return_value=quotes_overheat_healthy):
            df_oh = asp.evaluate_auction_pool("dummy_pool.csv")
            self.assertEqual(df_oh.iloc[0]["竞价得分"], 70)
            self.assertLess(df_oh.iloc[0]["竞价得分"], 75)
            self.assertIn("天量分歧", df_oh.iloc[0]["竞价判定"])

        # 4. 巨量滞涨惩罚测试：竞价放天量 (ratio > 10%)，但开盘微涨 0.2% (低于良性高开 0.5% 下限，未能形成良性高开且 < 4.0%)
        # POC上方(35) + 非良性高开(healthy_gap=False) + 触发巨量滞涨惩罚(-20) -> 得分 15
        quotes_stagnant = {
            "sz000001": {
                "name": "平安银行",
                "open_price": 10.02, # 高开 0.2%
                "pre_close": 10.0,
                "auction_amount": 1500.0, # 天量
                "quote_time": f"{today_str}092530",
            }
        }
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pandas.read_csv", return_value=watch_df), \
             patch("src.raw_archive.archive_auction_snapshot", return_value="dummy_snap.json"), \
             patch.object(asp, "get_realtime_tx_quotes", return_value=quotes_stagnant):
            df_stag = asp.evaluate_auction_pool("dummy_pool.csv")
            self.assertEqual(df_stag.iloc[0]["竞价得分"], 15)
            self.assertIn("天量分歧", df_stag.iloc[0]["竞价判定"])

    def test_stale_snapshot_excluded_per_stock(self):
        """单股快照时间戳无效（旧快照）时：不打分、数据有效=False、保留标记行；
        同批其他时间戳正常的标的照常打分（整批有效率 7/8 ≥ 85% 时量能校验仍生效）。"""
        codes = [f"00000{i}" for i in range(1, 9)]
        watch_df = pd.DataFrame([
            {"代码": c, "名称": f"S{c}", "评分": 85, "POC上沿": 10.0,
             "流通市值": 1e10, "5日均额(万)": 10000.0}
            for c in codes
        ])
        today_str = datetime.now().strftime("%Y%m%d")
        prev_str = (datetime.now() - timedelta(days=1)).strftime("%Y%m%d")
        quotes = {}
        for i, c in enumerate(codes):
            ts = today_str if i < 7 else prev_str  # 最后一只用昨天的快照时间戳
            quotes["sz" + c] = {"name": f"S{c}", "open_price": 10.2, "pre_close": 10.0,
                                "auction_amount": 200.0, "quote_time": f"{ts}092530"}
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pandas.read_csv", return_value=watch_df), \
             patch("src.raw_archive.archive_auction_snapshot", return_value="dummy_snap.json"), \
             patch.object(asp, "get_realtime_tx_quotes", return_value=quotes):
            df = asp.evaluate_auction_pool("dummy_pool.csv")
            self.assertEqual(len(df), 8)
            good = df[df["代码"] == "000001"].iloc[0]
            bad = df[df["代码"] == "000008"].iloc[0]
            self.assertEqual(good["竞价得分"], 100)
            self.assertTrue(good["数据有效"])
            self.assertEqual(good["报价时间"], f"{today_str}092530")
            self.assertEqual(bad["竞价得分"], 0)
            self.assertFalse(bad["数据有效"])
            self.assertIn("快照时间无效", bad["竞价判定"])


if __name__ == "__main__":
    unittest.main()

