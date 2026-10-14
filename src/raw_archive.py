"""每日原始数据存档：竞价快照原文 + 分钟线原样落盘。

免费接口拿不到历史竞价快照，新浪 1 分钟线也只保留最近约 8 个交易日。
每天存一份原始数据，几个月后就有了别人拿不到的历史数据，可以真正做回测。

目录（已被 .gitignore 的 data/ 规则排除，不进 git）：
  src/data/raw/auction/tx_auction_{YYYYMMDD}.json.gz   09:25 腾讯竞价快照原文（含每次轮询）+ 解析结果
  src/data/raw/minute/sina_1min_{YYYYMMDD}.csv.gz      当日相关标的的新浪 1 分钟线（原始列 + symbol）

用法：
  python run_all.py archive              # 存今天（非交易日自动跳过），cron 16:20 调用
  python run_all.py archive 20261013     # 存指定交易日（新浪只保留最近约 8 个交易日）
  python run_all.py archive backfill     # 一次性补存最近 7 个交易日
"""
import gzip
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional

import pandas as pd

from . import logger

SRC_DIR = Path(__file__).resolve().parent
DATA_DIR = SRC_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
POOL_DIR = DATA_DIR / "pool"
TRADE_DIR = DATA_DIR / "trade"
BACKFILL_DAYS = 7


def _sym(code) -> str:
    c = str(code).strip()
    if c[:2] in ("sh", "sz", "bj"):
        return c
    c = c.zfill(6)
    return ("sh" if c.startswith("6") else "sz") + c


# ---------------------------------------------------------------- 竞价快照
def archive_auction_snapshot(trade_date: str, attempts: List[dict], quotes: dict,
                             meta: Optional[dict] = None, raw_dir=None) -> Path:
    """保存 09:25 竞价快照：每次轮询的腾讯原文 + 最终解析结果 + 有效性元信息。"""
    out_dir = Path(raw_dir or RAW_DIR) / "auction"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"tx_auction_{trade_date}.json.gz"
    if path.exists():  # 同一天重跑不覆盖，另存一份
        path = out_dir / f"tx_auction_{trade_date}_{datetime.now():%H%M%S}.json.gz"
    payload = {
        "trade_date": trade_date,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "source": "qt.gtimg.cn",
        "meta": meta or {},
        "attempts": attempts,
        "parsed": quotes,
    }
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    return path


def load_auction_snapshot(path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 分钟线
def _codes_from_csv(path: Path) -> set:
    try:
        df = pd.read_csv(path, dtype={"代码": str})
    except Exception as e:
        logger.warning("读取 %s 失败: %s", path, e)
        return set()
    if "代码" not in df.columns:
        return set()
    return {_sym(c) for c in df["代码"].dropna()}


def collect_symbols(trade_date: str) -> List[str]:
    """当天值得存的标的：
    - 今天竞价的候选（T 日买入）
    - 昨天竞价的候选（今天 T+1 卖出）
    - 今天盘后选出的新池子（明天竞价用）
    """
    from utils.trading_calendar import get_prev_trading_day
    prev = get_prev_trading_day(trade_date)
    prev2 = get_prev_trading_day(prev)
    files = [POOL_DIR / f"watch_pool_{d}.csv" for d in (trade_date, prev, prev2)]
    files += sorted(TRADE_DIR.glob(f"sniper_result_*_exec_{trade_date}.csv"))
    files += sorted(TRADE_DIR.glob(f"sniper_result_*_exec_{prev}.csv"))
    syms = set()
    for f in files:
        if f.exists():
            syms |= _codes_from_csv(f)
    return sorted(syms)


def archive_minute_bars(dates: Iterable[str], symbols: Optional[Iterable[str]] = None,
                        raw_dir=None, pause: float = 0.2) -> Dict[str, dict]:
    """每只标的只请求一次新浪分钟线，按日期拆分落盘；已有文件则合并去重。"""
    from .paper_tracker import _fetch_minute_raw  # 带重试；运行时导入，便于测试 mock

    dates = sorted({str(d) for d in dates})
    if symbols is None:
        syms = set()
        for d in dates:
            syms |= set(collect_symbols(d))
        symbols = sorted(syms)
    symbols = [_sym(s) for s in symbols]
    out_dir = Path(raw_dir or RAW_DIR) / "minute"
    out_dir.mkdir(parents=True, exist_ok=True)

    per_date = {d: [] for d in dates}
    missing = {d: [] for d in dates}
    for i, sym in enumerate(symbols):
        try:
            raw = _fetch_minute_raw(sym)
        except Exception as e:
            logger.warning("分钟线存档：%s 获取失败: %s", sym, e)
            raw = None
        if raw is None or raw.empty:
            for d in dates:
                missing[d].append(sym)
            continue
        raw = raw.copy()
        time_col = "day" if "day" in raw.columns else raw.columns[0]
        raw[time_col] = raw[time_col].astype(str)
        dkey = raw[time_col].str[:10].str.replace("-", "", regex=False)
        for d in dates:
            part = raw[dkey == d]
            if part.empty:
                missing[d].append(sym)
                continue
            part = part.copy()
            part.insert(0, "symbol", sym)
            per_date[d].append(part)
        if pause and i < len(symbols) - 1:
            time.sleep(pause)

    summary = {}
    for d in dates:
        if not per_date[d]:
            summary[d] = {"path": None, "symbols": 0, "rows": 0, "missing": missing[d]}
            logger.warning("分钟线存档 %s：没有取到任何数据（新浪只保留最近约 8 个交易日）", d)
            continue
        df = pd.concat(per_date[d], ignore_index=True)
        time_col = "day" if "day" in df.columns else df.columns[1]
        path = out_dir / f"sina_1min_{d}.csv.gz"
        if path.exists():
            old = pd.read_csv(path, dtype={"symbol": str, time_col: str})
            df = pd.concat([old, df], ignore_index=True)
        df[time_col] = df[time_col].astype(str)
        df = df.drop_duplicates(subset=["symbol", time_col], keep="last").sort_values(["symbol", time_col])
        df.to_csv(path, index=False, compression="gzip")
        summary[d] = {"path": str(path), "symbols": int(df["symbol"].nunique()), "rows": int(len(df)),
                      "missing": missing[d]}
        logger.info("分钟线存档 %s：%d 只 / %d 行 → %s（缺失 %d 只）",
                    d, summary[d]["symbols"], summary[d]["rows"], path, len(missing[d]))
    return summary


def recent_trading_days(n: int, end: Optional[str] = None) -> List[str]:
    from utils.trading_calendar import get_prev_trading_day, is_trading_day
    now = datetime.now()
    d = end or now.strftime("%Y%m%d")
    # 收盘数据 15:30 后才完整；之前补存从上一交易日开始
    if not is_trading_day(d) or (end is None and now.hour * 100 + now.minute < 1530):
        d = get_prev_trading_day(d)
    days = [d]
    while len(days) < n:
        days.append(get_prev_trading_day(days[-1]))
    return sorted(days)


def main(arg: Optional[str] = None) -> Dict[str, dict]:
    from utils.trading_calendar import is_trading_day
    if arg == "backfill":
        dates = recent_trading_days(BACKFILL_DAYS)
    elif arg:
        dates = [arg]
    else:
        today = datetime.now().strftime("%Y%m%d")
        if not is_trading_day(today):
            logger.info("非交易日 %s，跳过分钟线存档", today)
            return {}
        dates = [today]
    summary = archive_minute_bars(dates)
    for d, s in summary.items():
        print(f"[存档] {d}: {s['symbols']} 只 / {s['rows']} 行，缺失 {len(s['missing'])} 只 → {s['path']}")
    return summary


if __name__ == "__main__":
    import sys
    main(sys.argv[1].strip() if len(sys.argv) > 1 else None)