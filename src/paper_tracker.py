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
    return result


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
    from utils.trading_calendar import get_next_trading_day
    return get_next_trading_day(date_str)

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

def _get_prev_trading_day(date_str: str) -> str:
    """返回给定日期的上一个交易日（YYYYMMDD），避免周一 -1 = 周日的问题"""
    from utils.trading_calendar import get_prev_trading_day
    return get_prev_trading_day(date_str)



def _limit_prices(pre_close: float, code: str, name: str = "") -> tuple:
    """根据板块计算涨停/跌停价格（创业板/科创板 ±20%，主板 ST ±5%，其余 ±10%）"""
    if str(code).startswith(("688", "30")):
        up_ratio, down_ratio = 1.20, 0.80
    elif "ST" in str(name):
        up_ratio, down_ratio = 1.05, 0.95
    else:
        up_ratio, down_ratio = 1.10, 0.90
    return round(pre_close * up_ratio, 2), round(pre_close * down_ratio, 2)


def _get_daily_bar(symbol: str, trade_date: str) -> dict:
    """用 akshare 日线接口获取某天的 open/close/high/low/pre_close，返回 dict 或 None"""
    try:
        df = ak.stock_zh_a_hist(
            symbol=symbol.lstrip("shsz"),
            period="daily",
            start_date=trade_date,
            end_date=trade_date,
            adjust="",
        )
        if df.empty:
            return None
        r = df.iloc[0]
        return {
            "open":      float(r.get("开盘", 0) or 0),
            "close":     float(r.get("收盘", 0) or 0),
            "high":      float(r.get("最高", 0) or 0),
            "low":       float(r.get("最低", 0) or 0),
            "pre_close": round(float(r.get("收盘", 0) or 0) - float(r.get("涨跌额", 0) or 0), 2),
        }
    except Exception as e:
        logger.warning("日线获取失败 %s %s: %s", symbol, trade_date, e)
        return None


def _get_buy_window_df(symbol: str, trade_date: str) -> pd.DataFrame:
    """T 日 09:30–09:35 分钟线子表；失败返回空表。
    akshare stock_zh_a_minute 返回列名为 'day'，无 start_date/end_date 参数。"""
    try:
        df = ak.stock_zh_a_minute(symbol=symbol)  # 保留 sh/sz 前缀，去掉后接口取不到数据
        if df.empty:
            return df
        time_col = "day" if "day" in df.columns else "minute"  # 列名兼容
        df["_ts"] = df[time_col].astype(str)
        date_prefix = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:]}"
        day_df = df[df["_ts"].str.startswith(date_prefix)]
        if day_df.empty:
            return day_df
        return day_df[day_df["_ts"].str[11:16].between("09:30", "09:35")]
    except Exception as e:
        logger.warning("分钟线获取失败 %s %s: %s", symbol, trade_date, e)
        return pd.DataFrame()


def _vwap_of(sub) -> float:
    """分钟线子表算 VWAP；空表/异常返回 0"""
    try:
        if sub.empty:
            return 0.0
        return float((sub["close"].astype(float) * sub["volume"].astype(float)).sum()
                     / sub["volume"].astype(float).sum())
    except Exception:
        return 0.0


def _calc_vwap_minute(symbol: str, trade_date: str) -> float:
    """计算 T 日 09:30-09:35 区间 VWAP；失败返回 0"""
    return _vwap_of(_get_buy_window_df(symbol, trade_date))


def evaluate_day_settlement(trade_date: str = None) -> pd.DataFrame:
    """
    T+1 收盘后结算。

    口径：
      - trade_date  = T 日（竞价执行日，即买入日）
      - signal_date = T-1 日（选股信号日，从交易日历取上一交易日）
      - exit_date   = T+1 日（卖出日，从交易日历取下一交易日）
      - 买入价：T 日 09:30-09:35 VWAP（分钟线）；VWAP 缺失则跳过，不退回开盘价（防前视偏差）
      - T 日一字涨停：09:30–09:35 窗口内分钟线最低价 ≥ 涨停价 → 无法买入，跳过
      - 卖出价：T+1 日收盘价（或开盘价，均统计）
      - 一字涨停：T+1 日 open >= T+1 日涨停价 且 high == low → 无法卖出
      - 一字跌停：T+1 日 open <= T+1 日跌停价 且 high == low → 无法卖出
    """
    if trade_date is None:
        today_str = datetime.now().strftime("%Y%m%d")
        trade_date = _get_prev_trading_day(today_str)

    # 用交易日历获取 signal 和 exit 日期
    exit_date = _get_next_trading_day(trade_date)
    signal_date = _get_prev_trading_day(trade_date)

    TRADE_DIR.mkdir(parents=True, exist_ok=True)
    sniper_file = TRADE_DIR / f"sniper_result_{signal_date}_exec_{trade_date}.csv"
    if not sniper_file.exists():
        logger.error("未找到竞价决断文件: %s，无法进行结算", sniper_file)
        raise FileNotFoundError(f"Sniper result file for {trade_date} not found")

    sniper_df = pd.read_csv(sniper_file, dtype={"代码": str})
    if sniper_df.empty or "代码" not in sniper_df.columns:
        logger.warning("竞价决断文件为空: %s", sniper_file)
        return pd.DataFrame()
    if "数据有效" in sniper_df.columns:
        sniper_df = sniper_df[sniper_df["数据有效"].astype(str).str.lower().isin(["true", "1"])]
        if sniper_df.empty:
            logger.warning("竞价决断文件有效数据为空: %s", sniper_file)
            return pd.DataFrame()

    logger.info(
        "结算口径: 买入日=%s(T), 卖出日=%s(T+1), 信号日=%s(T-1)",
        trade_date, exit_date, signal_date,
    )

    settlement_rows = []
    for _, row in sniper_df.iterrows():
        code = str(row["代码"]).zfill(6)
        sym = ("sh" if code.startswith("6") else "sz") + code
        name = row.get("名称", "")
        score = row.get("竞价得分", 0)

        # ---------- T 日买入价：VWAP（09:30–09:35 窗口分钟线） ----------
        window_df = _get_buy_window_df(sym, trade_date)
        buy_vwap = _vwap_of(window_df)

        # ---------- T 日日线 ----------
        bar_t = _get_daily_bar(sym, trade_date)
        if bar_t is None:
            logger.warning("跳过 %s：T 日日线获取失败", code)
            continue

        # T 日一字涨停：窗口内分钟线最低价始终 ≥ 涨停价则买不进。
        # 不用全天 high==low：开盘涨停、盘中开板的票全天 high≠low，
        # 但 09:30–09:35 窗口内同样买不进。
        limit_up_t, _ = _limit_prices(bar_t["pre_close"], code, name)
        if not window_df.empty and float(window_df["low"].astype(float).min()) >= limit_up_t:
            logger.warning("跳过 %s：T 日 09:30–09:35 窗口内一字涨停无法买入", code)
            continue

        # VWAP 缺失时不退回开盘价：开盘价即 09:25 竞价价，信号本身来自竞价，
        # 用它成交等于前视偏差，宁可跳过
        if buy_vwap <= 0:
            logger.warning("跳过 %s：T 日 09:30–09:35 VWAP 缺失", code)
            continue

        # ---------- T+1 日卖出价 ----------
        bar_t1 = _get_daily_bar(sym, exit_date)
        if bar_t1 is None:
            logger.warning("跳过 %s：T+1 日(%s)日线获取失败", code, exit_date)
            continue

        open_t1  = bar_t1["open"]
        close_t1 = bar_t1["close"]
        high_t1  = bar_t1["high"]
        low_t1   = bar_t1["low"]
        pre_t1   = bar_t1["pre_close"]   # 即 T 日收盘价

        if pre_t1 <= 0 or open_t1 <= 0:
            continue

        # ---------- 涨跌停判定（T+1 日） ----------
        limit_up_price, limit_down_price = _limit_prices(pre_t1, code, name)
        is_limit_up   = open_t1 >= limit_up_price   and abs(high_t1 - low_t1) < 0.01
        is_limit_down = open_t1 <= limit_down_price and abs(high_t1 - low_t1) < 0.01

        if is_limit_up:
            status = "T+1一字涨停无法卖出"
            executable = False
        elif is_limit_down:
            status = "T+1一字跌停无法卖出"
            executable = False
        else:
            status = "可成交"
            executable = True

        # ---------- 收益计算（以 T+1 收盘卖出为基准） ----------
        sell_price  = close_t1 if executable else open_t1
        raw_return  = (sell_price - buy_vwap) / buy_vwap
        net_return  = raw_return - TOTAL_COST_RATE if executable else 0.0
        open_return = (open_t1 - buy_vwap) / buy_vwap  # 开盘即卖

        max_gain = (high_t1 - buy_vwap) / buy_vwap
        max_loss = (low_t1  - buy_vwap) / buy_vwap

        settlement_rows.append({
            "交易日期":        trade_date,
            "卖出日期":        exit_date,
            "代码":            code,
            "名称":            name,
            "竞价得分":        score,
            "买入价来源":      "VWAP",                      # fallback 已删，恒为 VWAP，留作审计
            "T日开盘价":       round(bar_t["open"], 4),
            "买入价(VWAP)":    round(buy_vwap, 4),
            "T+1开盘价":       round(open_t1, 4),
            "T+1收盘卖出价":   round(close_t1, 4),
            "T+1日内最高":     round(high_t1, 4),
            "T+1日内最低":     round(low_t1, 4),
            "可成交状态":      status,
            "开盘卖出收益%":   round(open_return * 100, 2),
            "收盘卖出毛收益%": round(raw_return * 100, 2),
            "交易成本(bps)":   round(TOTAL_COST_RATE * 10000, 1),
            "扣费净收益率%":   round(net_return * 100, 2),
            "日内最大浮盈%":   round(max_gain * 100, 2),
            "日内最大浮亏%":   round(max_loss * 100, 2),
            "胜负":            "盈利" if net_return > 0 else ("持平" if not executable else "亏损"),
        })

    if not settlement_rows:
        logger.warning("没有可结算的标的")
        return pd.DataFrame()

    res_df = pd.DataFrame(settlement_rows)
    exec_df   = res_df[res_df["可成交状态"] == "可成交"]
    strong_df = exec_df[exec_df["竞价得分"] >= 75]

    total_exec      = len(exec_df)
    win_count       = (exec_df["扣费净收益率%"] > 0).sum()
    win_rate        = (win_count / total_exec * 100) if total_exec > 0 else 0.0
    avg_net_ret     = exec_df["扣费净收益率%"].mean() if total_exec > 0 else 0.0
    strong_win_rate = ((strong_df["扣费净收益率%"] > 0).sum() / len(strong_df) * 100) if len(strong_df) > 0 else 0.0
    strong_avg_ret  = strong_df["扣费净收益率%"].mean() if len(strong_df) > 0 else 0.0

    print("\n" + "=" * 70)
    print(f"=== [{trade_date}→{exit_date}] 纸面交易 T+1 结算报告 ===")
    print(f"=== (扣除双边佣金/印花税/滑点 {SLIPPAGE_BPS}bps) ===")
    print("=" * 70)
    print(f"总评估标的: {len(res_df)} 只 | 可成交标的: {total_exec} 只")
    print(f"全池平均净收益: {avg_net_ret:+.2f}% | 全池胜率: {win_rate:.1f}%")
    print(f"强信号(≥75分): {len(strong_df)} 只 | 强信号胜率: {strong_win_rate:.1f}% | 强信号平均净收益: {strong_avg_ret:+.2f}%")
    print("=" * 70)
    if not strong_df.empty:
        print("\n[强信号标的明细]:")
        cols = ["代码", "名称", "竞价得分", "买入价(VWAP)", "T+1收盘卖出价", "扣费净收益率%", "日内最大浮盈%", "胜负"]
        print(strong_df[cols].to_string(index=False))

    # 归档到账本
    if LEDGER_PATH.exists():
        old_ledger = pd.read_csv(LEDGER_PATH, dtype={"代码": str})
        combined = pd.concat([old_ledger, res_df]).drop_duplicates(
            subset=["交易日期", "代码"], keep="last"
        )
        combined.to_csv(LEDGER_PATH, index=False, encoding="utf-8-sig")
    else:
        res_df.to_csv(LEDGER_PATH, index=False, encoding="utf-8-sig")

    logger.info("纸面交易结算账本已更新至: %s", LEDGER_PATH)
    return res_df

if __name__ == "__main__":
    date_arg = sys.argv[1].strip() if len(sys.argv) > 1 else None
    evaluate_day_settlement(date_arg)
