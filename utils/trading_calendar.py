# -*- coding: utf-8 -*-
"""
Utility for fetching Chinese A‑share trading calendar using akshare.
Provides a cached parquet file to avoid repeated network calls.
"""

import os
import logging
from pathlib import Path
import pandas as pd
import akshare as ak

logger = logging.getLogger(__name__)

# Cache location under project root's data directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = PROJECT_ROOT / "data"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CALENDAR_PATH = CACHE_DIR / "calendar.parquet"

def _fetch_calendar() -> pd.DataFrame:
    """Fetch full trading calendar from akshare and cache it as parquet."""
    df = ak.tool_trade_date_hist_sina()
    # Ensure column named 'trade_date' as string YYYYMMDD
    if "trade_date" not in df.columns:
        # akshare may use different column name; try common alternatives
        for col in df.columns:
            if "date" in col.lower():
                df = df.rename(columns={col: "trade_date"})
                break
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.strftime("%Y%m%d")
    df.to_parquet(CALENDAR_PATH, index=False)
    return df

import time

def get_trade_calendar(force_refresh: bool = False) -> pd.DataFrame:
    """Return cached calendar DataFrame. Refresh if missing, older than 7 days, or force_refresh=True."""
    if force_refresh or not CALENDAR_PATH.exists():
        return _fetch_calendar()
    # Refresh weekly (使用秒级时间戳，杜绝本地时区与 UTC 纪元相减的偏差)
    if time.time() - os.path.getmtime(CALENDAR_PATH) > 7 * 86400:
        return _fetch_calendar()
    return pd.read_parquet(CALENDAR_PATH)

def is_trading_day(date_str: str) -> bool:
    """Check if a date string (YYYYMMDD) is a trading day.
    
    If date_str exceeds cached range, force refreshes the calendar from akshare.
    If still beyond range, raises RuntimeError to prevent running on unverified dates.
    """
    cal = get_trade_calendar()
    trade_dates = set(cal["trade_date"].astype(str).tolist())
    if date_str in trade_dates:
        return True
    
    # 若超出缓存最大日期，强制刷新一次
    if trade_dates:
        max_date = max(trade_dates)
        if date_str > max_date:
            logger.info("日期 %s 超出缓存最大交易日 %s，尝试强制刷新交易日历...", date_str, max_date)
            cal = get_trade_calendar(force_refresh=True)
            trade_dates = set(cal["trade_date"].astype(str).tolist())
            if date_str in trade_dates:
                return True
            new_max = max(trade_dates) if trade_dates else "None"
            if date_str > new_max:
                raise RuntimeError(
                    f"日期 {date_str} 超出交易所日历覆盖范围 (最新已知: {new_max})，无法确认是否为交易日，请检查系统时间或更新数据源！"
                )
    return False

def get_next_trading_day(date_str: str) -> str:
    """返回给定日期 (YYYYMMDD) 之后的下一个交易日。"""
    cal = get_trade_calendar()
    dates = sorted(set(cal["trade_date"].astype(str)))
    if dates and date_str >= dates[-1]:
        cal = get_trade_calendar(force_refresh=True)
        dates = sorted(set(cal["trade_date"].astype(str)))
    for d in dates:
        if d > date_str:
            return d
    raise RuntimeError(f"未能找到 {date_str} 之后的交易日，已到达日历末尾")

def get_prev_trading_day(date_str: str) -> str:
    """返回给定日期 (YYYYMMDD) 之前的上一个交易日。"""
    cal = get_trade_calendar()
    dates = sorted(set(cal["trade_date"].astype(str)))
    # 若目标日期大于缓存最新日期，先刷新缓存，防止返回停滞在旧周期的日期
    if dates and date_str > dates[-1]:
        cal = get_trade_calendar(force_refresh=True)
        dates = sorted(set(cal["trade_date"].astype(str)))
    for d in reversed(dates):
        if d < date_str:
            return d
    raise RuntimeError(f"未能找到 {date_str} 之前的交易日，已到达日历头部")

