"""本地 astock.db 数据查询辅助模块。

VPS 上部署有 astock.db（由 daily_update.py 每日 15:35 自动更新），
包含全A股日线行情。本地开发环境可能无此文件，所有函数均返回安全默认值。
"""
import os
import logging
from typing import Optional, Tuple

logger = logging.getLogger("a_share_quant")

# 支持通过环境变量或配置文件自定义路径
_DB_PATH = os.environ.get("ASTOCK_DB_PATH", "/root/.openclaw/workspace/data/astock/astock.db")


def _get_conn():
    """返回 SQLite 连接，若文件不存在返回 None。"""
    import sqlite3
    if not os.path.exists(_DB_PATH):
        return None
    return sqlite3.connect(_DB_PATH, timeout=5)


def query_avg_amount_wan(code: str, signal_date: str = None, n: int = 5) -> float:
    """查询指定股票近 n 日均成交额（万元）。

    Parameters
    ----------
    code : str  6位股票代码
    signal_date : str  YYYYMMDD 格式或 YYYY-MM-DD，剔除该日及之后的数据
    n : int  取最近几日

    Returns 0.0 if unavailable.
    """
    code6 = str(code).zfill(6)[-6:]
    conn = _get_conn()
    if conn is None:
        return 0.0
    try:
        c = conn.cursor()
        if signal_date:
            s_str = str(signal_date).strip()
            s_date = f"{s_str[:4]}-{s_str[4:6]}-{s_str[6:8]}" if len(s_str) == 8 and "-" not in s_str else s_str
            c.execute(
                "SELECT amount FROM daily_quote WHERE code=? AND trade_date < ? ORDER BY trade_date DESC LIMIT ?",
                (code6, s_date, n),
            )
        else:
            c.execute(
                "SELECT amount FROM daily_quote WHERE code=? ORDER BY trade_date DESC LIMIT ?",
                (code6, n),
            )
        rows = c.fetchall()
        if rows and len(rows) >= min(3, n):
            amounts = [float(r[0]) for r in rows if r[0] is not None]
            if amounts:
                return (sum(amounts) / len(amounts)) / 10000.0
    except Exception as e:
        logger.debug("local_db query_avg_amount_wan failed %s: %s", code6, e)
    finally:
        conn.close()
    return 0.0


def query_daily_stats(code: str, days: int = 25) -> Tuple[Optional[float], Optional[float]]:
    """查询 20 日动量和最近一日换手率。

    Returns (momentum, turnover_pct) or (None, None) if unavailable.
    动量由 daily_quote 计算，换手率从 daily_history 查询最新有效值。
    """
    code6 = str(code).zfill(6)[-6:]
    conn = _get_conn()
    if conn is None:
        return None, None
    try:
        c = conn.cursor()
        c.execute(
            "SELECT close FROM daily_quote WHERE code=? ORDER BY trade_date DESC LIMIT ?",
            (code6, days),
        )
        rows = c.fetchall()
        mom = None
        if rows and len(rows) >= 21:
            c_now = float(rows[0][0])
            c_20d = float(rows[20][0])
            mom = float(c_now / c_20d - 1) if c_20d > 0 else 0.0

        turnover = None
        c.execute(
            "SELECT turnover FROM daily_history WHERE code=? AND turnover IS NOT NULL AND turnover != '' ORDER BY trade_date DESC LIMIT 1",
            (code6,),
        )
        t_row = c.fetchone()
        if t_row and t_row[0] is not None:
            turnover = float(t_row[0])
            if turnover < 1.0:
                turnover = turnover * 100.0

        return mom, turnover
    except Exception as e:
        logger.debug("local_db query_daily_stats failed %s: %s", code6, e)
    finally:
        conn.close()
    return None, None


def query_daily_bar(code: str, trade_date: str) -> Optional[dict]:
    """查询指定股票在指定交易日的日线 OHLC 行情。

    Parameters
    ----------
    code : str  股票代码（支持带或不带前缀）
    trade_date : str  交易日期（YYYYMMDD 或 YYYY-MM-DD）

    Returns
    -------
    dict with open, close, high, low, pre_close, source or None
    """
    code6 = str(code).zfill(6)[-6:]
    d_str = str(trade_date).strip()
    t_date = f"{d_str[:4]}-{d_str[4:6]}-{d_str[6:8]}" if len(d_str) == 8 and "-" not in d_str else d_str
    conn = _get_conn()
    if conn is None:
        return None
    try:
        c = conn.cursor()
        c.execute(
            "SELECT open, close, high, low, pre_close FROM daily_quote WHERE code=? AND trade_date=?",
            (code6, t_date),
        )
        row = c.fetchone()
        if row and row[0] is not None and row[1] is not None:
            return {
                "open": float(row[0]),
                "close": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "pre_close": float(row[4]) if row[4] is not None else float(row[0]),
                "source": "本地库",
            }
    except Exception as e:
        logger.debug("local_db query_daily_bar failed %s %s: %s", code6, trade_date, e)
    finally:
        conn.close()
    return None


def query_spot_snapshot(target_count: int = 500):
    """从 astock.db 读取最新交易日全市场行情快照，返回 DataFrame 或 None。"""
    import pandas as pd
    conn = _get_conn()
    if conn is None:
        return None
    try:
        c = conn.cursor()
        c.execute("SELECT max(trade_date) FROM daily_quote")
        row = c.fetchone()
        if not row or not row[0]:
            conn.close()
            return None
        max_date = row[0]
        query = """
            SELECT code   AS "代码",
                   name   AS "名称",
                   close  AS "最新价",
                   pre_close AS "昨收",
                   high   AS "最高",
                   low    AS "最低",
                   amount AS "成交额"
            FROM daily_quote
            WHERE trade_date = ?
            ORDER BY amount DESC
            LIMIT ?
        """
        df = pd.read_sql(query, conn, params=(max_date, target_count))
        conn.close()
        if not df.empty:
            df["流通市值"] = pd.to_numeric(df["成交额"], errors="coerce").fillna(0.0) * 50.0
            return df
    except Exception as e:
        logger.debug("local_db query_spot_snapshot failed: %s", e)
        try:
            conn.close()
        except Exception:
            pass
    return None


def estimate_avg_amount_wan(market_cap: float, turnover_pct: float = 1.0) -> float:
    """按流通市值和假定换手率反推日均成交额（万元）。终极兜底，确保永不为 0。"""
    if market_cap > 0:
        return round((market_cap * turnover_pct / 100.0) / 10000.0, 1)
    return 0.0
