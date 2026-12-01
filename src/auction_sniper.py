import logging
import os
from pathlib import Path
from datetime import datetime, timedelta
import akshare as ak
import requests
import pandas as pd
from tenacity import retry, stop_after_attempt, wait_exponential

from . import cfg, logger
from .local_db import query_avg_amount_wan, estimate_avg_amount_wan

# --------- Configurable thresholds (fallback to defaults) ---------
AUCTION_PRICE_MIN_PCT = cfg.get("AUCTION_PRICE_MIN_PCT", 0.5)  # %
AUCTION_PRICE_MAX_PCT = cfg.get("AUCTION_PRICE_MAX_PCT", 3.8)  # %
WATCH_POOL_FILE = cfg.get("OUTPUT_WATCH_POOL", "watch_pool_latest.csv")
AUCTION_AMOUNT_RATIO_THRESHOLD = cfg.get("AUCTION_AMOUNT_RATIO_THRESHOLD", 0.01)  # 竞价额占近5日均成交额的比例阈值
AUCTION_AMOUNT_MAX_RATIO = cfg.get("AUCTION_AMOUNT_MAX_RATIO", 0.10)  # 竞价成交额上限：5日均额的10%
_LAST_RAW = {"text": ""}  # 最近一次腾讯报价原文，供原始数据存档

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=5))
def get_realtime_tx_quotes(symbols):
    """Fetch realtime snapshot from Tencent (qt.gtimg.cn).
    Returns a dict keyed by symbol (e.g. "sh600000").
    """
    query_str = ",".join(symbols)
    url = f"http://qt.gtimg.cn/q={query_str}"
    resp = requests.get(url, timeout=3)
    resp.encoding = "gbk"
    resp.raise_for_status()
    _LAST_RAW["text"] = resp.text
    quotes = {}
    for line in resp.text.strip().split(";"):
        if not line or '="' not in line:
            continue
        code_part, data_part = line.split('="')
        sym = code_part.replace("v_", "").strip()
        fields = data_part.replace('"', '').split("~")
        if len(fields) > 37:
            quotes[sym] = {
                "name": fields[1],
                "open_price": float(fields[5]) if fields[5] else 0.0,   # 今开盘价 (09:25) 
                "pre_close": float(fields[4]) if fields[4] else 0.0,   # 昨收
                "auction_vol": float(fields[36]) if fields[36] else 0.0,  # 竞价成交量(手)
                "auction_amount": float(fields[37]) if fields[37] else 0.0,  # 竞价成交额(万)
                "quote_time": fields[30],  # 报价时间 YYYYMMDDHHMMSS
            }
    return quotes

def _is_auction_snapshot(quote_time: str, today_str: str) -> bool:
    """腾讯报价自带时间戳 fields[30]（YYYYMMDDHHMMSS）。
    只有当日 09:25:00–09:29:59 的快照才是集合竞价结果——此时累计成交额(fields[37]) == 竞价成交额。
    09:15–09:25 的是虚拟撮合价，09:30 以后混入了连续竞价成交。"""
    qt = str(quote_time or "").strip()
    if len(qt) < 14 or not qt[:14].isdigit():
        return False
    return qt[:8] == today_str and "092500" <= qt[8:14] <= "092959"


def evaluate_auction_pool(pool_path=None) -> pd.DataFrame:
    script_dir = Path(__file__).resolve().parent
    if pool_path is None:
        try:
            from utils.trading_calendar import get_prev_trading_day
            today_str = datetime.now().strftime("%Y%m%d")
            signal_date = get_prev_trading_day(today_str)
            target_path = script_dir / f"watch_pool_{signal_date}_exec_{today_str}.csv"
            # 若具体日期的执行文件未找到，回退到最新的固定名称观察池
            if not target_path.exists():
                latest_fallback = script_dir / "watch_pool_latest.csv"
                if latest_fallback.exists():
                    logger.info("未找到 %s，回退读取最新观察池 %s", target_path.name, latest_fallback.name)
                    target_path = latest_fallback
        except Exception as e:
            logger.warning("交易日历获取失败，回退至最新池: %s", e)
            target_path = script_dir / "watch_pool_latest.csv"
    else:
        target_path = Path(pool_path)

    if not target_path.exists():
        logger.error("未找到观察池文件: %s，请先运行选股流程", target_path)
        return pd.DataFrame()


    pool_df = pd.read_csv(target_path)
    if pool_df.empty or "代码" not in pool_df.columns:
        logger.warning("观察池文件为空或缺少代码列: %s", target_path)
        return pd.DataFrame()

    symbols = [
        ("sh" if str(c).startswith("6") else "sz") + str(c).zfill(6)
        for c in pool_df["代码"]
    ]
    logger.info("获取 %d 只标的的 09:25 集合竞价数据…", len(symbols))
    
    import time
    from datetime import time as _time

    today_str = datetime.now().strftime("%Y%m%d")
    # cron 09:24:20 启动：先等到 09:25:03 再抓，避免拿到 09:15–09:25 的虚拟撮合价后提前 break
    now = datetime.now()
    target = now.replace(hour=9, minute=25, second=3, microsecond=0)
    if now.replace(hour=9, minute=20, second=0, microsecond=0) <= now < target:
        wait_s = (target - now).total_seconds()
        logger.info("等待至 09:25:03 再抓取竞价快照（%.0f 秒）", wait_s)
        time.sleep(wait_s)

    def _ready(q):
        return q.get("open_price", 0) > 0 and _is_auction_snapshot(q.get("quote_time", ""), today_str)

    quotes = {}
    valid_count = 0
    raw_attempts = []  # 每次轮询的原文都存档，便于事后核对快照时点
    for attempt in range(15):  # 最多再等约 30 秒
        quotes = get_realtime_tx_quotes(symbols)
        raw_attempts.append({"fetched_at": datetime.now().isoformat(timespec="seconds"), "raw_text": _LAST_RAW["text"]})
        valid_count = sum(1 for q in quotes.values() if _ready(q))
        if valid_count >= len(symbols) * 0.85:
            break
        now = datetime.now()
        if now.hour == 9 and (now.minute == 25 or (now.minute == 26 and now.second <= 30)):
            logger.info("等待 09:25 竞价快照... (已就绪 %d/%d，2秒后重试 [第%d/15次])", valid_count, len(symbols), attempt + 1)
            time.sleep(2)
        else:
            break

    # 有效性以报价自带时间戳为准，不依赖本机时钟：≥85% 标的为当日 09:25:00–09:29:59 快照才算有效
    _valid_window = valid_count >= len(symbols) * 0.85
    sample_times = sorted({str(q.get("quote_time", "")) for q in quotes.values()})
    logger.info("竞价快照：有效 %d/%d，报价时间范围 %s ~ %s", valid_count, len(symbols),
                sample_times[0] if sample_times else "-", sample_times[-1] if sample_times else "-")
    if not _valid_window:
        logger.warning("有效竞价快照不足 85%%（%d/%d），整批竞价数据标记为无效", valid_count, len(symbols))

    # 原始数据存档（免费接口拿不到历史竞价快照，每天存一份才能回测）；失败不影响打分
    try:
        from .raw_archive import archive_auction_snapshot
        snap_path = archive_auction_snapshot(today_str, raw_attempts, quotes, {
            "valid_count": valid_count, "n_symbols": len(symbols), "valid": bool(_valid_window)})
        logger.info("竞价快照原文已存档: %s", snap_path)
    except Exception as e:
        logger.warning("竞价快照存档失败（不影响打分）: %s", e)

    evaluated = []
    n_invalid_snapshot = 0
    for _, row in pool_df.iterrows():
        code = str(row["代码"]).zfill(6)
        sym = ("sh" if code.startswith("6") else "sz") + code
        q = quotes.get(sym)
        if not q or q["pre_close"] <= 0:
            continue
        open_p = q["open_price"]
        if open_p <= 0:
            # 停牌或数据未就绪：无竞价信息，跳过不打分
            logger.debug("跳过 %s：open_price=0（停牌或数据未就绪）", code)
            continue
        pre_c = q["pre_close"]
        auction_pct = (open_p / pre_c - 1) * 100
        poc_high = float(row.get("POC上沿", 0))
        amt = q["auction_amount"]

        # ---- 逐股有效性（单股时间戳校验） ----
        # 只有当日 09:25:00–09:29:59 的快照才是集合竞价结果；旧快照、09:15–09:25 的
        # 虚拟撮合价、09:30 后混入连续竞价的报价都不算。时间戳无效的标的直接排除：
        # 不打分、不进结算，但保留一行标记（数据有效=False），便于看板告警和事后核对。
        quote_time = str(q.get("quote_time", ""))
        if not _is_auction_snapshot(quote_time, today_str):
            n_invalid_snapshot += 1
            evaluated.append({
                "代码": code,
                "名称": q.get("name", ""),
                "昨评分": row.get("评分", 0),
                "昨日POC上沿": poc_high,
                "开盘价": open_p,
                "竞价高开%": round(auction_pct, 2),
                "竞价金额(万)": round(amt, 1),
                "竞价判定": "快照时间无效",
                "竞价得分": 0,
                "报价时间": quote_time,
                "数据有效": False,
            })
            continue

        # ---- Decision rules ----
        signals = []
        is_above_poc = open_p >= poc_high if poc_high > 0 else False
        if is_above_poc:
            signals.append("开在POC上方")

        # 市值容错与自适应门槛 (支持 流通市值 与 流通市值(亿) 任意一列)
        market_cap = float(row.get("流通市值", 0) or 0)
        if market_cap <= 0 and "流通市值(亿)" in row:
            market_cap = float(row.get("流通市值(亿)", 0) or 0) * 1e8        # ---- 优先读取 T-1 选股时预算的历史均额与扫货门槛 ----
        # 字段"5日均额(万)"和"历史扫货门槛(万)"由 watch_pool_builder.screen_one 写入池子文件
        # 若旧版池子文件没有该字段，优先从本地 astock.db 读取，绝不阻塞网络走外网
        avg_amount_wan = float(row.get("5日均额(万)", 0) or 0)
        if avg_amount_wan <= 0:
            try:
                today_s = datetime.now().strftime("%Y%m%d")
                avg_amount_wan = query_avg_amount_wan(code, signal_date=today_s, n=5)
            except Exception as e:
                logger.debug("竞价模块本地均额查询失败 %s: %s", code, e)

        # 终极兜底：市值推算，竞价窗口绝不阻塞走外网
        if avg_amount_wan <= 0 and market_cap > 0:
            avg_amount_wan = estimate_avg_amount_wan(market_cap)

        AUCTION_AMOUNT_MAX_RATIO = cfg.get("AUCTION_AMOUNT_MAX_RATIO", 0.10)  # 竞价成交额上限：5日均额的10%
        amt_ratio = amt / avg_amount_wan if avg_amount_wan > 0 else 0.0
        amt_ok = _valid_window and (AUCTION_AMOUNT_RATIO_THRESHOLD <= amt_ratio <= AUCTION_AMOUNT_MAX_RATIO)
        amt_overheat = _valid_window and (amt_ratio > AUCTION_AMOUNT_MAX_RATIO)

        if _valid_window:
            if amt_ok:
                signals.append(f"竞价抢筹达标 (ratio={amt_ratio:.2%})")
            elif amt_overheat:
                signals.append(f"竞价天量分歧预警 (ratio={amt_ratio:.2%})")
        else:
            signals.append("抓取时间无效")

        healthy_gap = AUCTION_PRICE_MIN_PCT <= auction_pct <= AUCTION_PRICE_MAX_PCT
        if healthy_gap:
            signals.append("良性高开区间")

        # 修正权重：确保必须同时满足【开在POC上方 + 竞价量能合规 + 良性高开区间】才能达到 >= 75 分的强信号线
        score = 0
        if is_above_poc:
            score += 35
        if amt_ok:
            score += 30
        if healthy_gap:
            score += 35
        elif amt_overheat and auction_pct < 4.0:
            score -= 20  # 巨量滞涨惩罚

        evaluated.append({
            "代码": code,
            "名称": q["name"],
            "昨评分": row.get("评分", 0),
            "昨日POC上沿": poc_high,
            "开盘价": open_p,
            "竞价高开%": round(auction_pct, 2),
            "竞价金额(万)": round(amt, 1),
            "竞价判定": "+".join(signals) if signals else "表现平平",
            "竞价得分": score,
            "报价时间": quote_time,
            # 逐股有效：能走到这里的标的都通过了单股时间戳校验，不再用整批标志位冒充
            "数据有效": True,
        })

    if n_invalid_snapshot:
        logger.warning("竞价快照时间无效，已排除 %d 只（不打分、不结算）", n_invalid_snapshot)

    if not evaluated:
        logger.warning("没有符合条件的标的")
        return pd.DataFrame()

    return pd.DataFrame(evaluated).sort_values("竞价得分", ascending=False).reset_index(drop=True)

def main():
    from utils.trading_calendar import is_trading_day, get_prev_trading_day
    today_str = datetime.now().strftime("%Y%m%d")
    if not is_trading_day(today_str):
        logger.info(f"非交易日 {today_str}，跳过竞价抓取")
        return
    result_df = evaluate_auction_pool()
    if not result_df.empty:
        logger.info("\n===== 09:25 集合竞价决断排名（得分 >= 75 为强信号）=====\n%s", result_df.to_string(index=False))
        script_dir = Path(__file__).resolve().parent
        trade_dir = script_dir / "data" / "trade"
        trade_dir.mkdir(parents=True, exist_ok=True)
        signal_date = get_prev_trading_day(today_str)
        csv_history = trade_dir / f"sniper_result_{signal_date}_exec_{today_str}.csv"
        csv_latest = trade_dir / "sniper_result_latest.csv"
        result_df.to_csv(csv_history, index=False, encoding="utf-8-sig")
        result_df.to_csv(csv_latest, index=False, encoding="utf-8-sig")
        logger.info(f"09:25 决断结果已保存至 {csv_history} 及固定最新文件 {csv_latest}")

if __name__ == "__main__":
    main()

