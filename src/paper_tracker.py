import os
import sys
import logging
from pathlib import Path
from datetime import datetime, timedelta
import requests, re
import pandas as pd
import numpy as np
import akshare as ak
from typing import List, Dict
project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from src import cfg, logger


def fetch_tx_close_quotes(symbols: List[str]) -> Dict[str, Dict[str, float]]:
    """Fetch real‑time quote data from Tencent (qt.gtimg.cn).

    Returns a dict mapping each symbol to a sub‑dict containing:
        - ``close_price``   (current/latest price, index 3)
        - ``pre_close``     (previous close, index 4)
        - ``high_price``    (today's high, index 33)
        - ``low_price``     (today's low, index 34)

    The API response is plain text in GBK encoding, fields are ``~``‑separated.
    If a request fails or parsing error occurs, the corresponding symbol maps
    to ``None`` so the settlement flow can skip it gracefully.
    """
    result: Dict[str, Dict[str, float]] = {}
    for sym in symbols:
        try:
            url = f"http://qt.gtimg.cn/q={sym}"
            resp = requests.get(url, timeout=5)
            resp.encoding = "gbk"
            m = re.search(r"=\"([^\"]*)\";", resp.text)
            if not m:
                result[sym] = None
                continue
            fields = m.group(1).split("~")
            if len(fields) <= 34:
                result[sym] = None
                continue
            close_price = float(fields[3])
            pre_close = float(fields[4])
            high_price = float(fields[33])
            low_price = float(fields[34])
            result[sym] = {
                "close_price": close_price,
                "pre_close": pre_close,
                "high_price": high_price,
                "low_price": low_price,
            }
        except Exception:
            result[sym] = None


# 成本参数配置 (从环境变量或默认值读取)
COMMISSION_BPS = float(os.environ.get("COMMISSION_BPS", 2.5))   # 基点
STAMP_TAX_BPS = float(os.environ.get("STAMP_TAX_BPS", 5.0))
SLIPPAGE_BPS = float(os.environ.get("SLIPPAGE_BPS", 15.0))

# 综合交易成本率: 佣金*2 + 印花税 + 滑点
TOTAL_COST_RATE = (COMMISSION_BPS * 2 + STAMP_TAX_BPS + SLIPPAGE_BPS) / 10000.0

DATA_DIR = project_root / "src" / "data"
TRADE_DIR = DATA_DIR / "trade"
LEDGER_PATH = TRADE_DIR / "paper_trading_ledger.csv"

def _get_next_trading_day(date_str: str) -> str:
    """返回给定日期的下一个交易日（YYYYMMDD）"""
    from utils.trading_calendar import get_trade_calendar
    cal = get_trade_calendar()
    dates = sorted(set(cal["trade_date"].astype(str)))
    for d in dates:
        if d > date_str:
            return d
    return date_str

def _calc_vwap(symbol: str, trade_date: str) -> float:
    """计算 09:30‑09:35 区间的 VWAP（成交额 / 成交量），若获取失败返回 0.0"""
    try:
        df = ak.stock_zh_a_minute(symbol=symbol, start_date=trade_date, end_date=trade_date)
        if df.empty:
            return 0.0
        mask = (df["minute"] >= "09:30") & (df["minute"] <= "09:35")
        sub = df.loc[mask]
        if sub.empty:
            return 0.0
        vwap = (sub["close"] * sub["volume"]).sum() / sub["volume"].sum()
        return float(vwap)
    except Exception as e:
        logger.warning("VWAP calculation failed for %s on %s: %s", symbol, trade_date, e)
        return 0.0

def _get_open_price_next_day(symbol: str, trade_date: str) -> float:
    """获取 T+1 开盘价（若当天涨停则顺延至下一个可买日）"""
    try:
        next_day = _get_next_trading_day(trade_date)
        df = ak.stock_zh_a_minute(symbol=symbol, start_date=next_day, end_date=next_day)
        if df.empty:
            return 0.0
        row = df[df["minute"] == "09:31"]
        if not row.empty:
            return float(row.iloc[0]["close"])
        return float(df.iloc[0]["close"])
    except Exception as e:
        logger.warning("Open price fetch failed for %s on next day %s: %s", symbol, trade_date, e)
        return 0.0

def evaluate_day_settlement(trade_date: str = None) -> pd.DataFrame:
    """对某一天的竞价狙击结果进行 T+1 收盘结算与成本扣除统计"""
    if trade_date is None:
        trade_date = datetime.now().strftime("%Y%m%d")

    TRADE_DIR.mkdir(parents=True, exist_ok=True)
    signal_date = (datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
    sniper_file = TRADE_DIR / f"sniper_result_{signal_date}_exec_{trade_date}.csv"
    if not sniper_file.exists():
        logger.error("未找到当日竞价决断文件: %s，无法进行结算", sniper_file)
        raise FileNotFoundError(f"Sniper result file for {trade_date} not found")

    sniper_df = pd.read_csv(sniper_file, dtype={"代码": str})
    if sniper_df.empty or "代码" not in sniper_df.columns:
        logger.warning("竞价决断文件为空: %s", sniper_file)
        return pd.DataFrame()

    logger.info("正在对 %s 竞价标的执行 T+1 收盘结算 (含手续费与滑点扣除)...", trade_date)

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

        # VWAP 09:30‑09:35 作为入场价，若失败回退到 09:31 收盘价（近似）
        vwap_price = _calc_vwap(sym, trade_date)
        if vwap_price <= 0:
            vwap_price = q["close_price"]

        # T+1 开盘价（若涨停顺延）
        open_price_t1 = _get_open_price_next_day(sym, trade_date)
        if open_price_t1 <= 0:
            continue

        close_price = q["close_price"]
        pre_close = q["pre_close"]
        high_p = q["high_price"]
        low_p = q["low_price"]

        # 一字涨停判定（使用前一天收盘价比较）
        is_limit_up = (open_price_t1 >= pre_close * 1.095 and high_p == low_p)
        executable = not is_limit_up

        raw_return = (close_price - open_price_t1) / open_price_t1
        net_return = raw_return - TOTAL_COST_RATE if executable else 0.0
        max_intraday_gain = (high_p - open_price_t1) / open_price_t1
        max_intraday_loss = (low_p - open_price_t1) / open_price_t1

        settlement_rows.append({
            "交易日期": trade_date,
            "代码": code,
            "名称": name,
            "竞价得分": score,
            "入场价(VWAP)": round(vwap_price, 4),
            "T+1 开盘买入价": round(open_price_t1, 4),
            "收盘卖出价": round(close_price, 4),
            "日内最高价": round(high_p, 4),
            "日内最低价": round(low_p, 4),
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
    print(f"=== [{trade_date}] 纸面交易 T+1 结算报告 (扣除双边佣金/印花税/滑点 {SLIPPAGE_BPS}bps) ===")
    print("=" * 65)
    print(f"总评估标的: {len(res_df)} 只 | 可成交标的: {total_exec} 只")
    print(f"全池平均净收益: {avg_net_ret:+.2f}% | 全池胜率: {win_rate:.1f}%")
    print(f"强信号(≥75分): {len(strong_df)} 只 | 强信号胜率: {strong_win_rate:.1f}% | 强信号平均净收益: {strong_avg_ret:+.2f}%")
    print("=" * 65)
    print("\n[强信号标的明细]:")
    print(strong_df[["代码", "名称", "竞价得分", "T+1 开盘买入价", "收盘卖出价", "扣费净收益率%", "日内最大浮盈%", "胜负"]].to_string(index=False))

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




def fetch_tx_close_quotes(symbols: List[str]) -> Dict[str, Dict[str, float]]:
    """Fetch real‑time quote data from Tencent (qt.gtimg.cn).

    Returns a dict mapping each symbol to a sub‑dict containing:
        - ``close_price``   (current/latest price, index 3)
        - ``pre_close``     (previous close, index 4)

