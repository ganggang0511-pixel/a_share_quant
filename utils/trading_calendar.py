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

def get_trade_calendar() -> pd.DataFrame:
    """Return cached calendar DataFrame. Refresh if missing or older than 7 days."""
    if not CALENDAR_PATH.exists():
        return _fetch_calendar()
    # Refresh weekly
    if (pd.Timestamp.now() - pd.to_datetime(os.path.getmtime(CALENDAR_PATH), unit="s")).days > 7:
        return _fetch_calendar()
    return pd.read_parquet(CALENDAR_PATH)

def is_trading_day(date_str: str) -> bool:
    """Check if a date string (YYYYMMDD) is a trading day."""
    cal = get_trade_calendar()
    trade_dates = set(cal["trade_date"].astype(str).tolist())
    if date_str in trade_dates:
        return True
    # If date beyond max known, assume trading day (future dates)
    if trade_dates:
        max_date = max(trade_dates)
        if date_str > max_date:
            logger.info(f"{date_str} 超出缓存最大交易日 {max_date}，默认视为交易日")
            return True
    return False
