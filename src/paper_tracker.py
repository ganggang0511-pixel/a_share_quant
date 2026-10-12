# -*- coding: utf-8 -*-
"""
A股集合竞价纸面交易向前跟踪器 (Forward Paper Trading Tracker)
包含完整交易成本模型：
- 双边佣金 (默认万2.5)
- 卖出印花税 (默认万5)
- 开盘竞价滑点 (默认15 bps)
- 一字涨停无法买入检测
"""

import os
import sys
import logging
from pathlib import Path
from datetime import datetime
import requests
import pandas as pd
import numpy as np

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from src import cfg, logger

# 成本参数配置 (从环境变量或默认值读取)
COMMISSION_BPS = float(os.environ.get("COMMISSION_BPS", 2.5))   # 基点
STAMP_TAX_BPS = float(os.environ.get("STAMP_TAX_BPS", 5.0))
SLIPPAGE_BPS = float(os.environ.get("SLIPPAGE_BPS", 15.0))

# 综合交易成本率: 佣金*2 + 印花税 + 滑点
TOTAL_COST_RATE = (COMMISSION_BPS * 2 + STAMP_TAX_BPS + SLIPPAGE_BPS) / 10000.0

DATA_DIR = project_root / "src" / "data"
TRADE_DIR = DATA_DIR / "trade"
LEDGER_PATH = TRADE_DIR / "paper_trading_ledger.csv"

def fetch_tx_close_quotes(symbols):
    """通过腾讯行情接口快速获取收盘切片 (open, high, low, close, pre_close)"""
    query_str = ",".join(symbols)
    url = f"http://qt.gtimg.cn/q={query_str}"
    resp = requests.get(url, timeout=5)
    resp.raise_for_status()
    quotes = {}
    for line in resp.text.strip().split(";"):
        if not line or '="' not in line:
            continue
        code_part, data_part = line.split('="')
        sym = code_part.replace("v_", "").strip()
        fields = data_part.replace('"', '').split("~")
        if len(fields) > 35:
            quotes[sym] = {
                "name": fields[1],
                "close_price": float(fields[3]) if fields[3] else 0.0,
                "pre_close": float(fields[4]) if fields[4] else 0.0,
                "open_price": float(fields[5]) if fields[5] else 0.0,
                "high_price": float(fields[33]) if fields[33] else 0.0,
                "low_price": float(fields[34]) if fields[34] else 0.0,
            }
    return quotes

def evaluate_day_settlement(trade_date: str = None) -> pd.DataFrame:
    """
    对某一天的竞价狙击结果进行收盘结算与成本扣除统计
    """
    if trade_date is None:
        trade_date = datetime.now().strftime("%Y%m%d")

    TRADE_DIR.mkdir(parents=True, exist_ok=True)
    sniper_file = TRADE_DIR / f"sniper_result_{trade_date}.csv"
    if not sniper_file.exists():
        latest_file = TRADE_DIR / "sniper_result_latest.csv"
        if latest_file.exists():
            sniper_file = latest_file
        else:
            logger.warning("未找到竞价决断文件: %s，无法进行结算", sniper_file)
            return pd.DataFrame()

    sniper_df = pd.read_csv(sniper_file, dtype={"代码": str})
    if sniper_df.empty or "代码" not in sniper_df.columns:
        logger.warning("竞价决断文件为空: %s", sniper_file)
        return pd.DataFrame()

    logger.info("正在对 %s 竞价标的执行收盘结算 (含手续费与滑点扣除)...", trade_date)

    symbols = [
        ("sh" if str(c).startswith("6") else "sz") + str(c).zfill(6)
        for c in sniper_df["代码"]
    ]
    quotes = fetch_tx_close_quotes(symbols)

    settlement_rows = []
    for _, row in sniper_df.iterrows():
        code = str(row["代码"]).zfill(6)
        sym = ("sh" if code.startswith("6") else "sz") + code
        name = row.get("名称", "")
        score = row.get("竞价得分", 0)

        q = quotes.get(sym)
        if not q or q["close_price"] <= 0:
            continue

        open_p = float(row.get("开盘价", q["open_price"]))
        close_p = q["close_price"]
        high_p = q["high_price"]
        low_p = q["low_price"]
        pre_close = q["pre_close"]

        if open_p <= 0:
            continue

        # 1. 一字涨停板判定 (开盘即封死涨停且全天一价，无法挂单买入)
        is_limit_up = (open_p >= pre_close * 1.095 and high_p == low_p)
        executable = not is_limit_up

        # 2. 收益计算 (开盘买入，收盘平仓，扣除双边佣金+印花税+竞价滑点)
        raw_return = (close_p - open_p) / open_p
        net_return = raw_return - TOTAL_COST_RATE if executable else 0.0
        max_intraday_gain = (high_p - open_p) / open_p
        max_intraday_loss = (low_p - open_p) / open_p

        settlement_rows.append({
            "交易日期": trade_date,
            "代码": code,
            "名称": name,
            "竞价得分": score,
            "开盘买入价": open_p,
            "收盘卖出价": close_p,
            "日内最高价": high_p,
            "日内最低价": low_p,
            "可成交状态": "可成交" if executable else "一字涨停无法买入",
            "毛收益率%": round(raw_return * 100, 2),
            "交易成本(bps)": round(TOTAL_COST_RATE * 10000, 1),
            "扣费净收益率%": round(net_return * 100, 2),
            "日内最大浮盈%": round(max_intraday_gain * 100, 2),
            "日内最大浮亏%": round(max_intraday_loss * 100, 2),
            "胜负": "盈利" if net_return > 0 else ("持平" if not executable else "亏损")
        })

    if not settlement_rows:
        return pd.DataFrame()

    res_df = pd.DataFrame(settlement_rows)
    exec_df = res_df[res_df["可成交状态"] == "可成交"]
    strong_df = exec_df[exec_df["竞价得分"] >= 75]

    win_count = (exec_df["扣费净收益率%"] > 0).sum()
    total_exec = len(exec_df)
    win_rate = (win_count / total_exec * 100) if total_exec > 0 else 0.0
    avg_net_ret = exec_df["扣费净收益率%"].mean() if total_exec > 0 else 0.0

    strong_win_rate = ((strong_df["扣费净收益率%"] > 0).sum() / len(strong_df) * 100) if len(strong_df) > 0 else 0.0
    strong_avg_ret = strong_df["扣费净收益率%"].mean() if len(strong_df) > 0 else 0.0

    print("\n" + "=" * 65)
    print(f"=== [{trade_date}] 纸面交易向前结算报告 (扣除双边佣金/印花税/滑点 25bps) ===")
    print("=" * 65)
    print(f"总评估标的: {len(res_df)} 只 | 可成交标的: {total_exec} 只")
    print(f"全池平均净收益: {avg_net_ret:+.2f}% | 全池胜率: {win_rate:.1f}%")
    print(f"强信号(≥75分): {len(strong_df)} 只 | 强信号胜率: {strong_win_rate:.1f}% | 强信号平均净收益: {strong_avg_ret:+.2f}%")
    print("=" * 65)
    print("\n[强信号标的明细]:")
    print(strong_df[["代码", "名称", "竞价得分", "开盘买入价", "收盘卖出价", "扣费净收益率%", "日内最大浮盈%", "胜负"]].to_string(index=False))

    # 归档到账本
    if LEDGER_PATH.exists():
        old_ledger = pd.read_csv(LEDGER_PATH, dtype={"代码": str})
        combined = pd.concat([old_ledger, res_df]).drop_duplicates(subset=["交易日期", "代码"], keep="last")
        combined.to_csv(LEDGER_PATH, index=False, encoding="utf-8-sig")
    else:
        res_df.to_csv(LEDGER_PATH, index=False, encoding="utf-8-sig")

    logger.info("纸面交易结算账本已更新至: %s", LEDGER_PATH)
    return res_df

if __name__ == "__main__":
    date_arg = sys.argv[1].strip() if len(sys.argv) > 1 else None
    evaluate_day_settlement(date_arg)
