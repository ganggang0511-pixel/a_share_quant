"""看板统计 + 原始数据存档（离线，网络层全部 mock）。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
FIX = Path(__file__).resolve().parent / "fixtures"

# (竞价得分, 扣费净收益率%)；None 表示跳过/未成交
DAYS = {
    "20261012": [(100, 2.0), (75, 1.0), (35, -1.0), (35, -2.0), (60, 0.5), (75, None)],
    "20261013": [(100, 3.0), (75, -0.5), (35, -1.5), (35, -0.5), (60, 1.0), (75, 2.0)],
}
NEXT = {"20261012": "20261013", "20261013": "20261014"}


def _write_fixture(tmp: Path):
    rows, sniper = [], {}
    for d, items in DAYS.items():
        for i, (score, ret) in enumerate(items):
            code = f"30000{i}"
            rows.append({"交易日期": d, "卖出日期": NEXT[d], "代码": code, "名称": f"S{i}", "竞价得分": score,
                         "可成交状态": "可成交" if ret is not None else "跳过:买入价缺失",
                         "扣费净收益率%": ret, "交易成本(bps)": 25.0})
            # 竞价高开% 与收益同序 → 该因子 IC 应为 1
            sniper.setdefault(d, []).append({"代码": code, "名称": f"S{i}", "竞价得分": score,
                                             "竞价高开%": ret if ret is not None else 0.0, "数据有效": True})
    pd.DataFrame(rows).to_csv(tmp / "ledger.csv", index=False, encoding="utf-8-sig")
    for d, s in sniper.items():
        pd.DataFrame(s).to_csv(tmp / f"sniper_result_x_exec_{d}.csv", index=False, encoding="utf-8-sig")
    # 一天竞价快照无效 → 应出现告警
    pd.DataFrame([{"代码": "300009", "竞价得分": 0, "数据有效": False}]).to_csv(
        tmp / "sniper_result_x_exec_20261014.csv", index=False, encoding="utf-8-sig")


class TestDashboard(unittest.TestCase):
    def setUp(self):
        from src import dashboard as db
        self.db = db
        self.tmp = Path(tempfile.mkdtemp())
        _write_fixture(self.tmp)
        self.df = db.load_ledger(self.tmp / "ledger.csv")

    def test_daily_stats(self):
        d = self.db.daily_stats(self.df).set_index("T日")
        self.assertEqual(d.loc["20261012", "可成交"], 5)
        self.assertEqual(d.loc["20261012", "跳过/未成交"], 1)
        self.assertAlmostEqual(d.loc["20261012", "胜率%"], 60.0)
        self.assertAlmostEqual(d.loc["20261012", "平均净收益%"], 0.1, places=2)
        self.assertAlmostEqual(d.loc["20261012", "强信号平均净收益%"], 1.5, places=2)
        self.assertAlmostEqual(d.loc["20261013", "累计%"], 0.68, places=2)

    def test_limit_down_included_in_book_stats(self):
        # T+1 一字跌停无法卖出的账面亏损：不进可成交口径，但必须进账面口径
        rows = pd.DataFrame([
            {"交易日期": "20261012", "卖出日期": "20261013", "代码": "300001", "名称": "A",
             "竞价得分": 100, "可成交状态": "可成交", "扣费净收益率%": 2.0, "交易成本(bps)": 25.0},
            {"交易日期": "20261012", "卖出日期": "20261013", "代码": "300002", "名称": "B",
             "竞价得分": 75, "可成交状态": "可成交", "扣费净收益率%": 1.0, "交易成本(bps)": 25.0},
            {"交易日期": "20261012", "卖出日期": "20261013", "代码": "300003", "名称": "C",
             "竞价得分": 100, "可成交状态": "T+1一字跌停无法卖出", "扣费净收益率%": -9.0, "交易成本(bps)": 25.0},
        ])
        rows.to_csv(self.tmp / "ledger_ld.csv", index=False, encoding="utf-8-sig")
        df = self.db.load_ledger(self.tmp / "ledger_ld.csv")
        d = self.db.daily_stats(df).set_index("T日")
        self.assertAlmostEqual(d.loc["20261012", "平均净收益%"], 1.5, places=2)
        self.assertAlmostEqual(d.loc["20261012", "账面平均净收益%"], -2.0, places=2)
        self.assertEqual(d.loc["20261012", "一字跌停数"], 1)
        self.assertAlmostEqual(d.loc["20261012", "无法成交率%"], 33.3, places=1)

    def test_compound_nav_not_simple_sum(self):
        # 每天 +10%：简单相加是 20%，复利净值是 21%；第三天 -10% 后回撤 -10%
        rows = pd.DataFrame([
            {"交易日期": "20261012", "卖出日期": "20261013", "代码": "300001", "名称": "A",
             "竞价得分": 100, "可成交状态": "可成交", "扣费净收益率%": 10.0, "交易成本(bps)": 25.0},
            {"交易日期": "20261013", "卖出日期": "20261014", "代码": "300001", "名称": "A",
             "竞价得分": 100, "可成交状态": "可成交", "扣费净收益率%": 10.0, "交易成本(bps)": 25.0},
            {"交易日期": "20261014", "卖出日期": "20261015", "代码": "300001", "名称": "A",
             "竞价得分": 100, "可成交状态": "可成交", "扣费净收益率%": -10.0, "交易成本(bps)": 25.0},
        ])
        rows.to_csv(self.tmp / "ledger_comp.csv", index=False, encoding="utf-8-sig")
        df = self.db.load_ledger(self.tmp / "ledger_comp.csv")
        d = self.db.daily_stats(df).set_index("T日")
        self.assertAlmostEqual(d.loc["20261013", "累计%"], 21.0, places=2)
        self.assertAlmostEqual(d.loc["20261013", "最大回撤%"], 0.0, places=2)
        self.assertAlmostEqual(d.loc["20261014", "累计%"], 8.9, places=2)
        self.assertAlmostEqual(d.loc["20261014", "最大回撤%"], -10.0, places=2)

    def test_benchmark_excess(self):
        d = self.db.daily_stats(self.df, {"20261012": 0.6}).set_index("T日")
        self.assertAlmostEqual(d.loc["20261012", "超额%"], -0.5, places=2)
        self.assertTrue(pd.isna(d.loc["20261013", "超额%"]))

    def test_buckets(self):
        b = self.db.bucket_stats(self.df).set_index("得分分档")
        self.assertEqual(b.loc["35–59", "笔数"], 4)
        self.assertAlmostEqual(b.loc["35–59", "平均净收益%"], -1.25, places=2)
        self.assertIn("样本仅 2 个交易日", self.db.bucket_verdict(b.reset_index(), 2))

    def test_factor_ic(self):
        sn = self.db.load_sniper(self.tmp)
        ic = self.db.factor_ic(self.df, sn).set_index("因子")
        self.assertEqual(ic.loc["竞价高开%", "有效天数"], 2)
        self.assertAlmostEqual(ic.loc["竞价高开%", "平均IC"], 1.0, places=3)

    def test_load_sniper_legacy_fallback_and_default_validity(self):
        tmp_dir = Path(tempfile.mkdtemp())
        # 1. 写入老命名文件：缺少"数据有效"列
        old_sniper = pd.DataFrame([
            {"代码": "000001", "名称": "平安银行", "竞价得分": 80, "竞价高开%": 1.2}
        ])
        old_sniper.to_csv(tmp_dir / "sniper_result_20261012.csv", index=False, encoding="utf-8-sig")

        # 2. 写入新命名文件
        new_sniper = pd.DataFrame([
            {"代码": "300308", "名称": "中际旭创", "竞价得分": 90, "竞价高开%": 2.5, "数据有效": True}
        ])
        new_sniper.to_csv(tmp_dir / "sniper_result_20261012_exec_20261013.csv", index=False, encoding="utf-8-sig")

        sn = self.db.load_sniper(tmp_dir)
        self.assertEqual(len(sn), 2)
        self.assertIn("20261012", sn["交易日期"].values)
        self.assertIn("20261013", sn["交易日期"].values)
        # 老文件默认补齐"数据有效"=True
        self.assertTrue(sn["数据有效"].all())

    def test_build_html_offline(self):
        out = self.db.build_dashboard(with_benchmark=False, ledger_path=self.tmp / "ledger.csv",
                                      trade_dir=self.tmp, out_path=self.tmp / "dash.html")
        text = out.read_text(encoding="utf-8")
        for s in ("每日明细", "样本仅 2 个交易日", "20261014：竞价快照有效率不足", "<svg"):
            self.assertIn(s, text)
        self.assertTrue((self.tmp / "daily_stats.csv").exists())

    def test_empty_ledger(self):
        out = self.db.build_dashboard(with_benchmark=False, ledger_path=self.tmp / "nope.csv",
                                      trade_dir=self.tmp / "nope", out_path=self.tmp / "e.html")
        self.assertIn("暂无数据", out.read_text(encoding="utf-8"))

    def test_legacy_ledger_without_exit_date(self):
        legacy_csv = self.tmp / "legacy_ledger.csv"
        # 老口径列：缺少"卖出日期"
        legacy_csv.write_text(
            "交易日期,代码,名称,竞价得分,开盘买入价,收盘卖出价,可成交状态,扣费净收益率%\n"
            "20261012,300917,特发服务,100,33.75,32.03,可成交,-5.35\n",
            encoding="utf-8-sig"
        )
        df = self.db.load_ledger(legacy_csv)
        self.assertTrue(df.empty)
        # build_dashboard 在老口径下不崩溃，正常生成空看板
        out = self.db.build_dashboard(with_benchmark=True, ledger_path=legacy_csv,
                                      trade_dir=self.tmp / "nope", out_path=self.tmp / "legacy_dash.html")
        self.assertIn("暂无数据", out.read_text(encoding="utf-8"))


class TestLegacyLedgerArchival(unittest.TestCase):
    def setUp(self):
        from src import paper_tracker as pt
        self.pt = pt
        self.tmp = Path(tempfile.mkdtemp())
        self.trade_dir = self.tmp / "trade"
        self.trade_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_path = self.trade_dir / "paper_trading_ledger.csv"

    def test_legacy_ledger_archived_and_not_mixed(self):
        # 1. 写入带有 BOM 的老口径文件
        old_content = (
            "交易日期,代码,名称,竞价得分,开盘买入价,收盘卖出价,可成交状态,扣费净收益率%\n"
            "20261012,300917,特发服务,100,33.75,32.03,可成交,-5.35\n"
        )
        self.ledger_path.write_text(old_content, encoding="utf-8-sig")

        # 2. 构造新口径数据写入
        new_df = pd.DataFrame([{
            "交易日期": "20261013", "卖出日期": "20261014", "代码": "000001",
            "名称": "平安银行", "竞价得分": 100, "可成交状态": "可成交", "扣费净收益率%": 1.5
        }]).reindex(columns=self.pt.LEDGER_COLUMNS)

        self.pt.save_settlement_ledger(new_df, ledger_path=self.ledger_path)

        # 3. 验证 legacy 目录存在归档文件，且内容与原始文件完全一致
        legacy_dir = self.trade_dir / "legacy"
        self.assertTrue(legacy_dir.exists())
        legacy_files = list(legacy_dir.glob("paper_trading_ledger_legacy_*.csv"))
        self.assertEqual(len(legacy_files), 1)
        self.assertEqual(legacy_files[0].read_text(encoding="utf-8-sig"), old_content)

        # 4. 验证新账本包含'卖出日期'，且没有混入老列
        saved_df = pd.read_csv(self.ledger_path, dtype=str)
        self.assertIn("卖出日期", saved_df.columns)
        self.assertNotIn("开盘买入价", saved_df.columns)
        self.assertEqual(len(saved_df), 1)
        self.assertEqual(saved_df.iloc[0]["代码"], "000001")

    def test_tracker_fallback_to_legacy_sniper_file(self):
        # 模拟仅存在老命名 sniper 文件: sniper_result_{trade_date}.csv
        trade_date = "20261012"
        legacy_file = self.trade_dir / f"sniper_result_{trade_date}.csv"
        # 写入老格式（9列，无"数据有效"列）
        pd.DataFrame([
            {"代码": "000001", "名称": "平安银行", "昨评分": 75, "昨日POC上沿": 11.0,
             "开盘价": 11.2, "竞价高开%": 1.8, "竞价金额(万)": 5000, "竞价判定": "达标", "竞价得分": 80}
        ]).to_csv(legacy_file, index=False, encoding="utf-8-sig")

        with patch.object(self.pt, "TRADE_DIR", self.trade_dir), \
             patch.object(self.pt, "LEDGER_PATH", self.ledger_path), \
             patch.object(self.pt, "_get_buy_window_df", return_value=pd.DataFrame()), \
             patch.object(self.pt, "_vwap_of", return_value=11.2), \
             patch.object(self.pt, "_get_daily_bar") as mock_bar:
            # mock T 日与 T+1 日的日线行情
            mock_bar.side_effect = [
                {"open": 11.2, "close": 11.5, "high": 11.6, "low": 11.1, "pre_close": 11.0, "source": "东财"},
                {"open": 11.5, "close": 11.8, "high": 12.0, "low": 11.4, "pre_close": 11.5, "source": "东财"},
            ]
            res = self.pt.evaluate_day_settlement(trade_date)
            self.assertFalse(res.empty)
            self.assertEqual(res.iloc[0]["代码"], "000001")
            self.assertEqual(res.iloc[0]["胜负"], "盈利")
            # 确认账本已写入且包含"卖出日期"
            saved_df = pd.read_csv(self.ledger_path, dtype=str)
            self.assertIn("卖出日期", saved_df.columns)


class TestRawArchive(unittest.TestCase):
    def setUp(self):
        from src import raw_archive as ra, paper_tracker as pt
        self.ra, self.pt = ra, pt
        self.tmp = Path(tempfile.mkdtemp())

    def test_minute_archive_filters_date_and_dedupes(self):
        raw = pd.read_csv(FIX / "sina_minute_sz000001.csv")
        with patch.object(self.pt, "_fetch_minute_raw", return_value=raw):
            s1 = self.ra.archive_minute_bars(["20261013"], symbols=["000001"], raw_dir=self.tmp, pause=0)
            s2 = self.ra.archive_minute_bars(["20261013"], symbols=["000001"], raw_dir=self.tmp, pause=0)
        self.assertGreater(s1["20261013"]["rows"], 200)
        self.assertEqual(s1["20261013"]["rows"], s2["20261013"]["rows"])  # 重跑不重复
        df = pd.read_csv(s1["20261013"]["path"], dtype=str)
        self.assertEqual(set(df["symbol"]), {"sz000001"})
        self.assertTrue(df["day"].str.startswith("2026-10-13").all())

    def test_minute_archive_records_missing(self):
        with patch.object(self.pt, "_fetch_minute_raw", side_effect=RuntimeError("boom")):
            s = self.ra.archive_minute_bars(["20261013"], symbols=["600519"], raw_dir=self.tmp, pause=0)
        self.assertEqual(s["20261013"]["missing"], ["sh600519"])
        self.assertIsNone(s["20261013"]["path"])

    def test_auction_snapshot_roundtrip(self):
        attempts = [{"fetched_at": "2026-10-14T09:25:03", "raw_text": 'v_sz000001="51~平安银行~000001"'}]
        p = self.ra.archive_auction_snapshot("20261014", attempts, {"sz000001": {"open_price": 11.8}},
                                             {"valid": True}, raw_dir=self.tmp)
        p2 = self.ra.archive_auction_snapshot("20261014", attempts, {}, raw_dir=self.tmp)
        self.assertNotEqual(p, p2)  # 同日重跑不覆盖
        d = self.ra.load_auction_snapshot(p)
        self.assertEqual(d["attempts"][0]["raw_text"], attempts[0]["raw_text"])
        self.assertEqual(d["parsed"]["sz000001"]["open_price"], 11.8)


if __name__ == "__main__":
    unittest.main()