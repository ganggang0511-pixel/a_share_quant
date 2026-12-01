import os
import sys
import logging
from pathlib import Path
from datetime import datetime, timedelta
import requests, re
import pandas as pd
import numpy as np
import akshare as ak
from typing import List, Dict, Optional
import time
from tenacity import retry, stop_after_attempt, wait_exponential
project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from src import cfg, logger
from src.local_db import query_daily_bar
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout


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

# 策略口径版本：写进每笔结算记录，便于区分不同口径的历史数据。
# 1.1.0 = 统计口径修正版（一字跌停亏损纳入账面收益、逐股竞价快照校验、复利净值）。
STRATEGY_VERSION = "1.1.0"

DATA_DIR = project_root / "src" / "data"
TRADE_DIR = DATA_DIR / "trade"
LEDGER_PATH = TRADE_DIR / "paper_trading_ledger.csv"

def _get_next_trading_day(date_str: str) -> str:
    """返回给定日期的下一个交易日（YYYYMMDD）"""
    from utils.trading_calendar import get_next_trading_day
    return get_next_trading_day(date_str)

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


# 买入窗口：跳过 09:31 第一根。新浪 1 分钟线把 09:25 集合竞价成交并进了第一根
# （实测其 open 恒等于竞价价、量是第二根的 1.5–2.5 倍），会把 VWAP 拉向竞价价。
BUY_WINDOW_START = "09:32"
BUY_WINDOW_END = "09:36"
LIMIT_EPS = 0.005  # 涨跌停价比较的浮点容差
HIST_REQUEST_INTERVAL = float(os.environ.get("HIST_REQUEST_INTERVAL", 0.3))  # 东财请求间隔(秒)

LEDGER_COLUMNS = [
    "交易日期", "卖出日期", "代码", "名称", "竞价得分", "买入价来源", "T日开盘价", "买入价(VWAP)",
    "T+1开盘价", "T+1收盘卖出价", "T+1日内最高", "T+1日内最低", "可成交状态",
    "开盘卖出收益%", "收盘卖出毛收益%", "交易成本(bps)", "扣费净收益率%",
    "日内最大浮盈%", "日内最大浮亏%", "胜负", "日线来源", "策略版本", "数据质量",
]

_MINUTE_CACHE: Dict[str, pd.DataFrame] = {}


@retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=1, max=3), reraise=True)
def _fetch_hist_daily(code6: str, trade_date: str) -> pd.DataFrame:
    """东财日线，带单次 6 秒严格超时和 2 次重试，防止外网断连挂起"""
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            ak.stock_zh_a_hist,
            symbol=code6, period="daily",
            start_date=trade_date, end_date=trade_date, adjust="",
        )
        return future.result(timeout=6.0)


@retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=1, max=3), reraise=True)
def _fetch_minute_raw(symbol: str) -> pd.DataFrame:
    """新浪 1 分钟线，带单次 6 秒严格超时和 2 次重试，防止外网断连挂起"""
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(ak.stock_zh_a_minute, symbol=symbol, period="1")
        return future.result(timeout=6.0)


def _get_minute_df(symbol: str) -> pd.DataFrame:
    """分钟线（加 _date/_hm 辅助列），同一进程内按 symbol 缓存；失败返回空表且不缓存。"""
    if symbol in _MINUTE_CACHE:
        return _MINUTE_CACHE[symbol]
    try:
        df = _fetch_minute_raw(symbol)
    except Exception as e:
        logger.warning("分钟线获取失败 %s: %s", symbol, e)
        return pd.DataFrame()
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.copy()
    time_col = "day" if "day" in df.columns else "minute"
    ts = df[time_col].astype(str)
    df["_date"] = ts.str[:10].str.replace("-", "", regex=False)
    df["_hm"] = ts.str[11:16]
    for c in ("open", "high", "low", "close", "volume", "amount"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    _MINUTE_CACHE[symbol] = df
    return df


def _bar_from_minute(symbol: str, trade_date: str) -> dict:
    """用分钟线拼日线（东财失败时的备用源）。
    open=首根 open（即 09:25 竞价价），high/low=全天极值，close=15:00 那根 close，
    pre_close=上一交易日最后一根 close（未做除权调整，除权日涨跌停价会有偏差）。"""
    df = _get_minute_df(symbol)
    if df.empty:
        return None
    day = df[df["_date"] == trade_date]
    if day.empty or day["_hm"].iloc[-1] < "15:00":  # 无数据或当日未收盘
        return None
    prev = df[df["_date"] < trade_date]
    if prev.empty:
        return None
    return {
        "open": float(day["open"].iloc[0]),
        "close": float(day["close"].iloc[-1]),
        "high": float(day["high"].max()),
        "low": float(day["low"].min()),
        "pre_close": round(float(prev["close"].iloc[-1]), 2),
        "source": "分钟线",
    }


def _get_daily_bar(symbol: str, trade_date: str) -> dict:
    """某日 open/close/high/low/pre_close。
    1. 优先从本地 SQLite (astock.db) 毫秒级读取
    2. 本地缺失则走东财日线（带超时防护）
    3. 失败或为空则用分钟线拼日线；都失败返回 None。
    """
    code6 = symbol[-6:]
    # 1. 本地数据库快速读取
    bar = query_daily_bar(code6, trade_date)
    if bar is not None:
        return bar

    # 2. 东财日线
    try:
        df = _fetch_hist_daily(code6, trade_date)
        if df is not None and not df.empty:
            r = df.iloc[0]
            close = float(r["收盘"])
            return {
                "open": float(r["开盘"]),
                "close": close,
                "high": float(r["最高"]),
                "low": float(r["最低"]),
                "pre_close": round(close - float(r["涨跌额"]), 2),
                "source": "东财",
            }
    except Exception as e:
        logger.warning("东财日线失败 %s %s（已重试），改用分钟线拼日线: %s", symbol, trade_date, e)
    finally:
        time.sleep(HIST_REQUEST_INTERVAL)

    # 3. 分钟线拼日线
    bar = _bar_from_minute(symbol, trade_date)
    if bar is None:
        logger.warning("日线获取失败 %s %s：本地库、东财与分钟线均不可用", symbol, trade_date)
    return bar


def _get_buy_window_df(symbol: str, trade_date: str) -> pd.DataFrame:
    """T 日买入窗口（09:32–09:36，5 根）分钟线子表；失败返回空表。"""
    df = _get_minute_df(symbol)
    if df.empty:
        return df
    day = df[df["_date"] == trade_date]
    return day[day["_hm"].between(BUY_WINDOW_START, BUY_WINDOW_END)]


def _vwap_of(sub) -> float:
    """VWAP = Σamount / Σvolume（新浪 volume 单位为股）；无 amount 列时退回 Σclose·volume / Σvolume。"""
    try:
        if sub is None or sub.empty:
            return 0.0
        vol = float(sub["volume"].astype(float).sum())
        if vol <= 0:
            return 0.0
        if "amount" in sub.columns:
            return float(sub["amount"].astype(float).sum()) / vol
        return float((sub["close"].astype(float) * sub["volume"].astype(float)).sum()) / vol
    except Exception:
        return 0.0


def _calc_vwap_minute(symbol: str, trade_date: str) -> float:
    """计算 T 日买入窗口 VWAP；失败返回 0"""
    return _vwap_of(_get_buy_window_df(symbol, trade_date))


def save_settlement_ledger(res_df: pd.DataFrame, ledger_path: Optional[Path] = None) -> Path:
    """保存或追加结算结果到账本文件。
    若已存在文件缺少'卖出日期'列（老口径），自动原样归档到 legacy/ 目录，再按新口径新建写入。
    """
    target_path = Path(ledger_path or LEDGER_PATH)
    trade_dir = target_path.parent
    if target_path.exists():
        try:
            header_cols = pd.read_csv(target_path, nrows=0).columns.tolist()
        except Exception:
            header_cols = []

        if "卖出日期" not in header_cols:
            today_str = datetime.now().strftime("%Y%m%d")
            legacy_dir = trade_dir / "legacy"
            legacy_dir.mkdir(parents=True, exist_ok=True)
            legacy_path = legacy_dir / f"paper_trading_ledger_legacy_{today_str}.csv"
            if legacy_path.exists():
                legacy_path = legacy_dir / f"paper_trading_ledger_legacy_{today_str}_{datetime.now().strftime('%H%M%S')}.csv"
            import shutil
            shutil.move(str(target_path), str(legacy_path))
            logger.warning("检测到老口径账本缺少'卖出日期'列，已原样归档至: %s", legacy_path)
            res_df.to_csv(target_path, index=False, encoding="utf-8-sig")
        else:
            old_ledger = pd.read_csv(target_path, dtype={"代码": str, "交易日期": str, "卖出日期": str})
            combined = pd.concat([old_ledger, res_df]).drop_duplicates(
                subset=["交易日期", "代码"], keep="last"
            )
            combined.to_csv(target_path, index=False, encoding="utf-8-sig")
    else:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        res_df.to_csv(target_path, index=False, encoding="utf-8-sig")

    logger.info("纸面交易结算账本已更新至: %s", target_path)
    return target_path


def evaluate_day_settlement(trade_date: str = None) -> pd.DataFrame:
    """
    T+1 收盘后结算。

    口径：
      - trade_date  = T 日（竞价执行日，即买入日）
      - signal_date = T-1 日（选股信号日，从交易日历取上一交易日）
      - exit_date   = T+1 日（卖出日，从交易日历取下一交易日）
      - 买入价：T 日 09:32-09:36 分钟线 VWAP（跳过含竞价成交的 09:31 首根）；缺失则跳过，不退回开盘价（防前视偏差）
      - T 日涨停买不进：买入窗口内分钟线最低价 ≥ 涨停价 → 跳过
      - 日线：东财优先（重试 3 次），失败用分钟线拼日线；跳过的票也写入账本并标明原因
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
        legacy_sniper_file = TRADE_DIR / f"sniper_result_{trade_date}.csv"
        if legacy_sniper_file.exists():
            logger.info("未找到新命名竞价决断文件，回退读取老命名竞价文件: %s", legacy_sniper_file)
            sniper_file = legacy_sniper_file
        else:
            logger.error("未找到竞价决断文件: %s 或 %s，无法进行结算", sniper_file, legacy_sniper_file)
            raise FileNotFoundError(f"Sniper result file for {trade_date} not found")

    sniper_df = pd.read_csv(sniper_file, dtype={"代码": str})
    if sniper_df.empty or "代码" not in sniper_df.columns:
        logger.warning("竞价决断文件为空: %s", sniper_file)
        return pd.DataFrame()
    if "数据有效" not in sniper_df.columns:
        sniper_df["数据有效"] = True
    sniper_df = sniper_df[sniper_df["数据有效"].astype(str).str.lower().isin(["true", "1"])]
    if sniper_df.empty:
        logger.warning("竞价决断文件有效数据为空: %s", sniper_file)
        return pd.DataFrame()

    logger.info(
        "结算口径: 买入日=%s(T), 卖出日=%s(T+1), 信号日=%s(T-1)",
        trade_date, exit_date, signal_date,
    )

    settlement_rows = []
    skip_counts: Dict[str, int] = {}

    def _skip(code, name, score, reason, bar_t=None):
        """跳过的票也写进账本（标明原因），才知道分母有多大"""
        skip_counts[reason] = skip_counts.get(reason, 0) + 1
        logger.warning("跳过 %s：%s", code, reason)
        settlement_rows.append({
            "交易日期": trade_date, "卖出日期": exit_date,
            "代码": code, "名称": name, "竞价得分": score,
            "买入价来源": "缺失",
            "T日开盘价": round(bar_t["open"], 4) if bar_t else None,
            "可成交状态": f"跳过:{reason}",
            "胜负": "未成交",
            "策略版本": STRATEGY_VERSION,
            "数据质量": "缺失",
        })

    for _, row in sniper_df.iterrows():
        code = str(row["代码"]).zfill(6)
        sym = ("sh" if code.startswith("6") else "sz") + code
        name = row.get("名称", "")
        score = row.get("竞价得分", 0)

        # ---------- T 日买入价：09:32–09:36 窗口 VWAP（跳过含竞价量的 09:31 首根） ----------
        window_df = _get_buy_window_df(sym, trade_date)
        buy_vwap = _vwap_of(window_df)

        # ---------- T 日日线（东财，失败退回分钟线拼日线） ----------
        bar_t = _get_daily_bar(sym, trade_date)
        if bar_t is None:
            _skip(code, name, score, "T日日线缺失")
            continue

        # T 日涨停买不进：窗口内分钟线最低价始终 ≥ 涨停价。
        # 不用全天 high==low：开盘涨停、盘中开板的票全天 high≠low，但窗口内同样买不进。
        limit_up_t, _ = _limit_prices(bar_t["pre_close"], code, name)
        if not window_df.empty and float(window_df["low"].astype(float).min()) >= limit_up_t - LIMIT_EPS:
            _skip(code, name, score, "T日涨停买不进", bar_t)
            continue

        # VWAP 缺失时不退回开盘价：开盘价即 09:25 竞价价，信号本身来自竞价，用它成交等于前视偏差
        if buy_vwap <= 0:
            _skip(code, name, score, "买入价缺失", bar_t)
            continue

        # ---------- T+1 日卖出价 ----------
        bar_t1 = _get_daily_bar(sym, exit_date)
        if bar_t1 is None:
            _skip(code, name, score, "T+1日线缺失", bar_t)
            continue

        open_t1  = bar_t1["open"]
        close_t1 = bar_t1["close"]
        high_t1  = bar_t1["high"]
        low_t1   = bar_t1["low"]
        pre_t1   = bar_t1["pre_close"]   # 即 T 日收盘价

        if pre_t1 <= 0 or open_t1 <= 0:
            _skip(code, name, score, "T+1数据异常", bar_t)
            continue

        # ---------- 涨跌停判定（T+1 日卖出侧） ----------
        limit_up_price, limit_down_price = _limit_prices(pre_t1, code, name)
        one_price = abs(high_t1 - low_t1) < 0.01
        is_limit_up   = one_price and open_t1 >= limit_up_price - LIMIT_EPS
        is_limit_down = one_price and open_t1 <= limit_down_price + LIMIT_EPS

        if is_limit_down:
            status = "T+1一字跌停无法卖出"   # 买盘枯竭，被套；按收盘价计账面亏损
        elif is_limit_up:
            status = "可成交(一字涨停)"      # 封单充沛，持仓随时可卖
        else:
            status = "可成交"

        sell_price  = close_t1
        raw_return  = (sell_price - buy_vwap) / buy_vwap
        net_return  = raw_return - TOTAL_COST_RATE
        open_return = (open_t1 - buy_vwap) / buy_vwap  # 开盘即卖
        max_gain = (high_t1 - buy_vwap) / buy_vwap
        max_loss = (low_t1  - buy_vwap) / buy_vwap
        daily_source = f"{bar_t.get('source', '东财')}/{bar_t1.get('source', '东财')}"
        # 数据质量：T 日或 T+1 日的日线若有一日是用分钟线拼出来的，标为部分回退
        data_quality = "分钟线拼日线" if "分钟线" in daily_source else "完整"

        settlement_rows.append({
            "交易日期":        trade_date,
            "卖出日期":        exit_date,
            "代码":            code,
            "名称":            name,
            "竞价得分":        score,
            "买入价来源":      f"VWAP {BUY_WINDOW_START}-{BUY_WINDOW_END}",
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
            "胜负":            "盈利" if net_return > 0 else ("亏损" if net_return < 0 else "持平"),
            "日线来源":        daily_source,
            "策略版本":        STRATEGY_VERSION,
            "数据质量":        data_quality,
        })

    if not settlement_rows:
        logger.warning("没有可结算的标的")
        return pd.DataFrame()

    res_df = pd.DataFrame(settlement_rows).reindex(columns=LEDGER_COLUMNS)
    exec_df   = res_df[res_df["可成交状态"].astype(str).str.startswith("可成交")]
    strong_df = exec_df[exec_df["竞价得分"] >= 75]

    total_exec      = len(exec_df)
    win_count       = (exec_df["扣费净收益率%"] > 0).sum()
    win_rate        = (win_count / total_exec * 100) if total_exec > 0 else 0.0
    avg_net_ret     = exec_df["扣费净收益率%"].mean() if total_exec > 0 else 0.0
    strong_win_rate = ((strong_df["扣费净收益率%"] > 0).sum() / len(strong_df) * 100) if len(strong_df) > 0 else 0.0
    strong_avg_ret  = strong_df["扣费净收益率%"].mean() if len(strong_df) > 0 else 0.0
    # 账面口径：所有已结算且算出收益的标的（含 T+1 一字跌停无法卖出的账面亏损），
    # 与“可成交”口径分开展示，避免只看可成交标的带来的幸存者偏差。
    book_df = res_df[res_df["扣费净收益率%"].notna()]
    limit_down_count = int(res_df["可成交状态"].astype(str).str.startswith("T+1一字跌停").sum())
    book_avg_ret = book_df["扣费净收益率%"].mean() if len(book_df) > 0 else 0.0
    book_win_rate = ((book_df["扣费净收益率%"] > 0).sum() / len(book_df) * 100) if len(book_df) > 0 else 0.0

    print("\n" + "=" * 70)
    print(f"=== [{trade_date}→{exit_date}] 纸面交易 T+1 结算报告 ===")
    print(f"=== (扣除综合成本 {TOTAL_COST_RATE * 10000:.1f}bps: 佣金*2 {COMMISSION_BPS*2}bps + 印花税 {STAMP_TAX_BPS}bps + 滑点 {SLIPPAGE_BPS}bps) ===")
    print("=" * 70)
    print(f"总评估标的: {len(res_df)} 只 | 可成交标的: {total_exec} 只")
    skip_desc = "，".join(f"{k} {v} 只" for k, v in skip_counts.items()) or "无"
    print(f"跳过: {sum(skip_counts.values())} 只（{skip_desc}）")
    print(f"全池平均净收益: {avg_net_ret:+.2f}% | 全池胜率: {win_rate:.1f}%")
    print(f"账面平均净收益（含一字跌停）: {book_avg_ret:+.2f}% | 账面胜率: {book_win_rate:.1f}% | 一字跌停无法卖出: {limit_down_count} 只")
    print(f"强信号(≥75分): {len(strong_df)} 只 | 强信号胜率: {strong_win_rate:.1f}% | 强信号平均净收益: {strong_avg_ret:+.2f}%")
    print("=" * 70)
    if not strong_df.empty:
        print("\n[强信号标的明细]:")
        cols = ["代码", "名称", "竞价得分", "买入价(VWAP)", "T+1收盘卖出价", "扣费净收益率%", "日内最大浮盈%", "胜负"]
        print(strong_df[cols].to_string(index=False))

    # 归档到账本
    save_settlement_ledger(res_df)
    return res_df

if __name__ == "__main__":
    date_arg = sys.argv[1].strip() if len(sys.argv) > 1 else None
    evaluate_day_settlement(date_arg)
