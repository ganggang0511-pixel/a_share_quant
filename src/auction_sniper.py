import logging
import os
from pathlib import Path
from datetime import datetime
import requests
import pandas as pd
from tenacity import retry, stop_after_attempt, wait_exponential

from . import cfg, logger

# --------- Configurable thresholds (fallback to defaults) ---------
AUCTION_AMOUNT_THRESHOLD_SMALL = cfg.get("AUCTION_AMOUNT_THRESHOLD_SMALL", 800.0)  # 万元
AUCTION_AMOUNT_THRESHOLD_LARGE = cfg.get("AUCTION_AMOUNT_THRESHOLD_LARGE", 2000.0)  # 万元
AUCTION_PRICE_MIN_PCT = cfg.get("AUCTION_PRICE_MIN_PCT", 0.5)  # %
AUCTION_PRICE_MAX_PCT = cfg.get("AUCTION_PRICE_MAX_PCT", 3.8)  # %
WATCH_POOL_FILE = cfg.get("OUTPUT_WATCH_POOL", "watch_pool_latest.csv")

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=5))
def get_realtime_tx_quotes(symbols):
    """Fetch realtime snapshot from Tencent (qt.gtimg.cn).
    Returns a dict keyed by symbol (e.g. "sh600000").
    """
    query_str = ",".join(symbols)
    url = f"http://qt.gtimg.cn/q={query_str}"
    resp = requests.get(url, timeout=3)
    resp.raise_for_status()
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
            }
    return quotes

def evaluate_auction_pool(pool_path=None) -> pd.DataFrame:
    script_dir = Path(__file__).resolve().parent
    if pool_path is None:
        target_path = script_dir / WATCH_POOL_FILE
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
    
    # 集合竞价切片等待机制：A股09:25:00撮合，沪市/科创/创业板通常在 09:25:05~09:25:25 陆续完成广播
    import time
    quotes = {}
    for attempt in range(15):  # 最多等待约30秒
        quotes = get_realtime_tx_quotes(symbols)
        valid_count = sum(1 for q in quotes.values() if q.get("open_price", 0) > 0)
        if valid_count >= len(symbols) * 0.85:
            break
        now = datetime.now()
        # 宽容窗口：09:24:20 ~ 09:26:30
        if now.hour == 9 and ((now.minute == 24 and now.second >= 20) or now.minute == 25 or (now.minute == 26 and now.second <= 30)):
            logger.info("等待交易所 09:25 撮合切片广播... (已就绪 %d/%d，2秒后重试 [第%d/15次])", valid_count, len(symbols), attempt + 1)
            time.sleep(2)
        else:
            break

    evaluated = []
    for _, row in pool_df.iterrows():
        code = str(row["代码"]).zfill(6)
        sym = ("sh" if code.startswith("6") else "sz") + code
        q = quotes.get(sym)
        if not q or q["pre_close"] <= 0:
            continue
        open_p = q["open_price"]
        pre_c = q["pre_close"]
        auction_pct = (open_p / pre_c - 1) * 100
        poc_high = float(row.get("POC上沿", 0))
        amt = q["auction_amount"]

        # ---- Decision rules ----
        signals = []
        is_above_poc = open_p >= poc_high if poc_high > 0 else False
        if is_above_poc:
            signals.append("开在POC上方")

        # 市值容错与自适应门槛 (支持 流通市值 与 流通市值(亿) 任意一列)
        market_cap = float(row.get("流通市值", 0) or 0)
        if market_cap <= 0 and "流通市值(亿)" in row:
            market_cap = float(row.get("流通市值(亿)", 0) or 0) * 1e8

        amt_ok = amt >= (AUCTION_AMOUNT_THRESHOLD_LARGE if market_cap >= 2e10 else AUCTION_AMOUNT_THRESHOLD_SMALL)
        if amt_ok:
            signals.append("竞价抢筹达标")

        healthy_gap = AUCTION_PRICE_MIN_PCT <= auction_pct <= AUCTION_PRICE_MAX_PCT
        if healthy_gap:
            signals.append("良性高开区间")

        # 打分（可自行调节权重）
        score = 0
        if is_above_poc:
            score += 40
        if amt_ok:
            score += 35
        if healthy_gap:
            score += 25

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
        })

    if not evaluated:
        logger.warning("没有符合条件的标的")
        return pd.DataFrame()

    return pd.DataFrame(evaluated).sort_values("竞价得分", ascending=False).reset_index(drop=True)

def main():
    result_df = evaluate_auction_pool()
    if not result_df.empty:
        logger.info("\n===== 09:25 集合竞价决断排名（得分 >= 75 为强信号）=====\n%s", result_df.to_string(index=False))
        script_dir = Path(__file__).resolve().parent
        trade_dir = script_dir / "data" / "trade"
        trade_dir.mkdir(parents=True, exist_ok=True)
        today_str = datetime.now().strftime("%Y%m%d")
        csv_history = trade_dir / f"sniper_result_{today_str}.csv"
        csv_latest = trade_dir / "sniper_result_latest.csv"
        result_df.to_csv(csv_history, index=False, encoding="utf-8-sig")
        result_df.to_csv(csv_latest, index=False, encoding="utf-8-sig")
        logger.info(f"09:25 决断结果已保存至 {csv_history} 及 {csv_latest}")

if __name__ == "__main__":
    main()
