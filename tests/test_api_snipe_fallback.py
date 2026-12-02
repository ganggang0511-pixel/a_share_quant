# -*- coding: utf-8 -*-
"""测试 /api/snipe 在 09:30 后现抓快照失效时回退到已存盘的 09:25 结果。

背景：evaluate_auction_pool 每次调用都现抓腾讯快照，只有当日
09:25:00–09:29:59 的快照才有效；09:30 后再调 /api/snipe 会得到全 0 分、
数据有效=False 的无效结果。回退逻辑要求：现抓全无效且未指定历史池时，
返回当日 09:25 定时任务存盘的 sniper_result_latest.csv（注明
source=saved_09:25_result）；存盘文件缺失/非当日/全无效时不回退。
"""
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import api_server


def _invalid_df():
    """现抓失效时的返回：全行数据有效=False、竞价得分 0。"""
    return pd.DataFrame([{
        "代码": "300814", "名称": "中富电路", "昨评分": 83,
        "昨日POC上沿": 101.025, "开盘价": 103.18, "竞价高开%": 1.76,
        "竞价金额(万)": 206.0, "竞价判定": "快照时间无效",
        "竞价得分": 0, "报价时间": "20261202102030", "数据有效": False,
    }])


def _valid_df():
    """现抓有效时的返回：一行有效、竞价得分 70。"""
    df = _invalid_df()
    df.loc[0, "竞价判定"] = "开在POC上方+良性高开区间"
    df.loc[0, "竞价得分"] = 70
    df.loc[0, "报价时间"] = "20261202092500"
    df.loc[0, "数据有效"] = True
    return df


def _saved_csv_text(quote_time):
    return (
        "代码,名称,昨评分,昨日POC上沿,开盘价,竞价高开%,竞价金额(万),竞价判定,竞价得分,报价时间,数据有效\n"
        f"300814,中富电路,83,101.025,103.18,1.76,206.0,开在POC上方+良性高开区间,70,{quote_time},True\n"
        f"688835,高凯技术,80,284.134,302.55,3.97,4078.0,开在POC上方+竞价抢筹达标 (ratio=8.45%),65,{quote_time},True\n"
    )


class TestApiSnipeSavedFallback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.trade_dir = Path(self.tmp) / "src" / "data" / "trade"
        self.trade_dir.mkdir(parents=True)
        self._orig_root = api_server.project_root
        api_server.project_root = Path(self.tmp)
        self.today = datetime.now().strftime("%Y%m%d")
        self.yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y%m%d")

    def tearDown(self):
        api_server.project_root = self._orig_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_saved(self, quote_time):
        (self.trade_dir / "sniper_result_latest.csv").write_text(
            _saved_csv_text(quote_time), encoding="utf-8-sig")

    def test_fallback_returns_saved_result_when_live_invalid(self):
        """现抓全无效 + 当日存盘在 → 返回存盘结果并注明来源。"""
        self._write_saved(f"{self.today}092500")
        with patch.object(api_server, "evaluate_auction_pool", return_value=_invalid_df()):
            res = api_server.api_snipe(pool_date=None)
        self.assertEqual(res.get("source"), "saved_09:25_result")
        self.assertEqual(res["total_evaluated"], 2)
        self.assertEqual(res["strong_signal_count"], 0)
        self.assertEqual(res["all_rankings"][0]["竞价得分"], 70)
        self.assertEqual(res["all_rankings"][0]["代码"], "300814")

    def test_no_fallback_when_live_valid(self):
        """现抓有效 → 直接返回现抓结果，不贴 saved 来源。"""
        self._write_saved(f"{self.today}092500")
        with patch.object(api_server, "evaluate_auction_pool", return_value=_valid_df()):
            res = api_server.api_snipe(pool_date=None)
        self.assertNotEqual(res.get("source"), "saved_09:25_result")
        self.assertEqual(res["total_evaluated"], 1)
        self.assertEqual(res["all_rankings"][0]["竞价得分"], 70)

    def test_no_fallback_when_saved_is_stale(self):
        """存盘是昨日的 → 不回退，返回现抓的无效结果。"""
        self._write_saved(f"{self.yesterday}092500")
        with patch.object(api_server, "evaluate_auction_pool", return_value=_invalid_df()):
            res = api_server.api_snipe(pool_date=None)
        self.assertNotEqual(res.get("source"), "saved_09:25_result")
        self.assertEqual(res["total_evaluated"], 1)
        self.assertEqual(res["all_rankings"][0]["竞价得分"], 0)

    def test_no_fallback_when_saved_missing(self):
        """无存盘文件 → 不回退，返回现抓的无效结果。"""
        with patch.object(api_server, "evaluate_auction_pool", return_value=_invalid_df()):
            res = api_server.api_snipe(pool_date=None)
        self.assertNotEqual(res.get("source"), "saved_09:25_result")
        self.assertEqual(res["total_evaluated"], 1)


if __name__ == "__main__":
    unittest.main()
