import os
import sys
import time
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import requests
import logging
from pathlib import Path
from tenacity import retry, stop_after_attempt, wait_exponential

from . import cfg, logger
from .stock_analyzer import StockAdvancedAnalyzer, AnalyzerReport
from .local_db import (
    query_avg_amount_wan,
    query_daily_stats,
    query_spot_snapshot,
    estimate_avg_amount_wan,
)

# ---------- Configurable parameters (fallback to defaults) ----------
POOL_STYLE = cfg.get("POOL_STYLE", "small_cap")
MIN_MARKET_CAP_YI = cfg.get("MIN_MARKET_CAP_YI", 30.0)
MAX_MARKET_CAP_YI = cfg.get("MAX_MARKET_CAP_YI", 200.0)
MIN_AMOUNT_YI = cfg.get("MIN_AMOUNT_YI", 2.0)
MIN_TURNOVER_PCT = cfg.get("MIN_TURNOVER_PCT", 3.5)
MAX_TURNOVER_PCT = cfg.get("MAX_TURNOVER_PCT", 20.0)
MAX_TICK_CANDIDATES = cfg.get("MAX_TICK_CANDIDATES", 40)
TOP_N = cfg.get("TOP_N", 300)
# 1. 将并发线程数拆分为日线并发与分笔并发
DAILY_WORKERS = max(1, int(cfg.get("MAX_WORKERS", 8)))
# Windows 下仅对调用 py_mini_racer 的分笔拉取强制单线程，日线拉取保持多线程并发
TICK_WORKERS = 1 if os.name == "nt" else DAILY_WORKERS
MAX_WORKERS = TICK_WORKERS  # 兼容向后引用
MOMENTUM_DAYS = cfg.get("MOMENTUM_DAYS", 20)
DAY_RISE_BRAKE_RATIO = cfg.get("DAY_RISE_BRAKE_RATIO", 0.8)
POC_DISTANCE_MAX = cfg.get("POC_DISTANCE_MAX", 0.05)

# ---------- Helper functions ----------
def _fetch_spot(target_count: int = 500) -> pd.DataFrame:
    """Fetch current market snapshot prioritizing high-turnover stocks.
    Uses fast ranked API first (avoids OpenSSL issues and 70-page slow crawl),
    falling back to AkShare EM / Sina, and finally local SQLite snapshot.
    """
    url = "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
    pages = max(3, (target_count + 99) // 100)
    all_data = []
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "http://vip.stock.finance.sina.com.cn/",
    }
    proxies = {
        "http": "socks5h://172.17.0.1:10808",
        "https": "socks5h://172.17.0.1:10808",
    }

    try:
        with requests.Session() as s:
            for p in range(1, pages + 1):
                params = {
                    "page": str(p),
                    "num": "100",
                    "sort": "amount",
                    "asc": "0",
                    "node": "hs_a",
                    "symbol": "",
                    "_s_r_a": "page"
                }
                res = None
                try:
                    res = s.get(url, params=params, headers=headers, timeout=4)
                    if res.status_code != 200:
                        res = None
                except Exception:
                    pass

                # 若直连失败（如 VPS 环境受限），尝试本地 proxy
                if res is None and os.name != "nt":
                    try:
                        res = s.get(url, params=params, headers=headers, proxies=proxies, timeout=8)
                    except Exception:
                        break

                if res and res.status_code == 200:
                    try:
                        raw = res.json()
                        if not raw:
                            break
                        all_data.extend(raw)
                    except Exception:
                        break

        if all_data and len(all_data) >= 50:
            df = pd.DataFrame(all_data)
            df = df.rename(columns={
                "symbol": "代码",
                "name": "名称",
                "trade": "最新价",
                "settlement": "昨收",
                "high": "最高",
                "low": "最低",
                "amount": "成交额",
                "nmc": "流通市值_万"
            })
            df["流通市值"] = pd.to_numeric(df["流通市值_万"], errors="coerce") * 10000
            return df
    except Exception as e:
        logger.warning("Fast ranked spot fetch failed (%s), falling back to AkShare...", e)

    try:
        return __import__("akshare").stock_zh_a_spot_em()
    except Exception:
        try:
            fallback_df = __import__("akshare").stock_zh_a_spot()
            col_map = {
                "code": "代码",
                "name": "名称",
                "trade": "最新价",
                "settlement": "昨收",
                "amount": "成交额",
                "nmc": "流通市值_万",
                "mktcap": "总市值_万"
            }
            fallback_df = fallback_df.rename(columns=col_map)
            fallback_df["流通市值"] = pd.to_numeric(fallback_df["流通市值_万"], errors="coerce") * 10000
            return fallback_df
        except Exception as e:
            logger.warning("AkShare spot fallback failed: %s", e)

    # 终极兜底：本地 astock.db 最新快照
    local_snap = query_spot_snapshot(target_count)
    if local_snap is not None and not local_snap.empty:
        logger.info("外网行情不可用，已从本地 astock.db 加载 %d 只标的快照", len(local_snap))
        return local_snap

    return pd.DataFrame()

def limit_prices(pre_close, code, name):
    try:
        pre_close = float(pre_close)
        if pre_close <= 0:
            return float("inf"), float("-inf")
    except Exception:
        return float("inf"), float("-inf")
    if str(code).startswith(("688", "30")):
        up, down = 1.20, 0.80
    elif "ST" in str(name):
        up, down = 1.05, 0.95
    else:
        up, down = 1.10, 0.90
    return round(pre_close * up, 2), round(pre_close * down, 2)

def to_tx_symbol(code):
    return ("sh" if str(code).startswith("6") else "sz") + str(code)

def _daily_stats(symbol: str):
    """Return (20‑day momentum, latest turnover %) for a given symbol.
    优先从本地 astock.db 查询；本地缺失或不全时 fallback 到 AkShare (带严格超时)。
    """
    code6 = symbol[-6:]
    mom, turnover = query_daily_stats(code6, days=MOMENTUM_DAYS + 5)
    if mom is not None and turnover is not None:
        return mom, turnover

    import akshare as ak
    from datetime import timedelta
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
    try:
        start_d = (datetime.now() - timedelta(days=60)).strftime("%Y%m%d")
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(ak.stock_zh_a_daily, symbol=symbol, start_date=start_d, adjust="qfq")
            df = future.result(timeout=6.0)
        if df is not None and len(df) >= MOMENTUM_DAYS + 1:
            closes = df["close"].values
            if mom is None:
                mom = float(closes[-1] / closes[-MOMENTUM_DAYS - 1] - 1)
            if turnover is None and "turnover" in df.columns:
                turnover = float(df["turnover"].values[-1]) * 100
        return mom, turnover
    except Exception as e:
        logger.debug("Daily stats fetch failed for %s: %s", symbol, e)
        return mom, turnover

def get_universe(top_n: int = TOP_N) -> pd.DataFrame:
    # 抓取前排活跃标的 (扩大到 800 只以覆盖大量中小市值活跃题材股)
    cols = ["代码", "名称", "最新价", "当日涨幅", "流通市值"]
    spot = _fetch_spot(target_count=max(800, top_n + 300))
    if spot.empty or "代码" not in spot.columns:
        logger.warning("无法获取全市场行情快照")
        return pd.DataFrame(columns=cols)

    spot["代码"] = spot["代码"].astype(str).str.replace(r"^(sh|sz|bj)", "", regex=True)
    df = spot[~spot["名称"].str.contains("ST", na=False)].copy()
    df = df[df["代码"].str.startswith(("6", "0", "3"))]
    if df.empty:
        return pd.DataFrame(columns=cols)

    # numeric conversion
    for col in ["昨收", "最高", "最低", "最新价", "成交额", "流通市值"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        else:
            df[col] = 0.0
    df["成交额"] = df["成交额"].fillna(0.0)
    df["流通市值"] = df["流通市值"].fillna(0.0)

    # limit price range & filter touched limit
    prices = [limit_prices(p, c, n) for p, c, n in zip(df["昨收"], df["代码"], df["名称"])]
    df["涨停价"] = [p[0] for p in prices]
    df["跌停价"] = [p[1] for p in prices]
    touched = (df["最高"] >= df["涨停价"] - 0.01) | (df["最低"] <= df["跌停价"] + 0.01)
    df = df[~touched]

    # brake on excessive rise
    df["当日涨幅"] = df["最新价"] / df["昨收"] - 1
    brake_line = (df["涨停价"] / df["昨收"] - 1) * DAY_RISE_BRAKE_RATIO
    df = df[(df["当日涨幅"] <= brake_line) & df["当日涨幅"].notna()]

    # 市值与成交额换算为亿元
    df["流通市值_亿"] = df["流通市值"] / 1e8
    df["成交额_亿"] = df["成交额"] / 1e8

    # 流动性底线过滤 (保证进出安全，防被关门打狗)
    df = df[df["成交额_亿"] >= MIN_AMOUNT_YI]

    # 根据选股风格 (POOL_STYLE) 执行市值分层过滤
    if POOL_STYLE == "small_cap":
        logger.info("当前选股风格: [中小盘高弹性题材] (流通市值 %.0f亿 ~ %.0f亿)", MIN_MARKET_CAP_YI, MAX_MARKET_CAP_YI)
        df = df[(df["流通市值_亿"] >= MIN_MARKET_CAP_YI) & (df["流通市值_亿"] <= MAX_MARKET_CAP_YI)]
        df = df.sort_values("成交额", ascending=False).head(top_n)
    elif POOL_STYLE == "large_cap":
        logger.info("当前选股风格: [大盘行业龙头] (流通市值 >= 200亿)")
        df = df[df["流通市值_亿"] >= 200.0]
        df = df.sort_values("成交额", ascending=False).head(top_n)
    elif POOL_STYLE == "balanced":
        logger.info("当前选股风格: [大盘+中小盘均衡配置]")
        half = max(10, top_n // 2)
        small = df[(df["流通市值_亿"] >= MIN_MARKET_CAP_YI) & (df["流通市值_亿"] <= MAX_MARKET_CAP_YI)].sort_values("成交额", ascending=False).head(half)
        large = df[df["流通市值_亿"] >= 200.0].sort_values("成交额", ascending=False).head(half)
        df = pd.concat([small, large], ignore_index=True)
    else:
        df = df.sort_values("成交额", ascending=False).head(top_n)

    return df[["代码", "名称", "最新价", "当日涨幅", "流通市值"]].reset_index(drop=True)

def apply_daily_filters(universe: pd.DataFrame) -> pd.DataFrame:
    if universe.empty or "代码" not in universe.columns:
        return pd.DataFrame()
    codes = universe["代码"].tolist()
    semaphore = None
    if DAILY_WORKERS > 0:
        semaphore = __import__("threading").Semaphore(DAILY_WORKERS)

    def _safe_stats(code):
        if semaphore:
            with semaphore:
                return _daily_stats(to_tx_symbol(code))
        else:
            return _daily_stats(to_tx_symbol(code))

    with ThreadPoolExecutor(max_workers=DAILY_WORKERS) as pool:
        stats = list(pool.map(_safe_stats, codes))

    uni = universe.copy()
    uni["20日涨幅"] = [s[0] for s in stats]
    uni["换手率"] = [round(s[1], 2) if s[1] is not None else None for s in stats]
    valid = uni.dropna(subset=["20日涨幅", "换手率"])

    def check_turnover(row):
        mv_yi = row["流通市值"] / 1e8
        to = row["换手率"]
        if mv_yi >= 200:
            return 1.2 <= to <= 10.0
        else:
            return MIN_TURNOVER_PCT <= to <= MAX_TURNOVER_PCT

    liquid = valid[valid.apply(check_turnover, axis=1)]
    if len(liquid) < 15:
        logger.warning("达到换手率要求的标的不足 15 只 (%d 只)，适度放宽换手率底线至 2.5%%", len(liquid))
        liquid = valid[valid["换手率"] >= 2.5]
        if len(liquid) < 10:
            logger.warning("放宽后依然不足 10 只，使用全量有效标的")
            liquid = valid

    # 关键改进：摒弃纯追高动量！
    # 剔除 20日涨幅透支严重 (>35%) 的高位接盘标的
    # 剔除 20日跌幅过深 (<-10%) 的阴跌弱势股
    healthy_mom = liquid[(liquid["20日涨幅"] >= -0.05) & (liquid["20日涨幅"] <= 0.35)].copy()
    if len(healthy_mom) < 15:
        logger.info("健康动量区间标的不足 15 只，扩大到全量活跃池")
        healthy_mom = liquid.copy()

    # 优选原则：短线温和放量、量价蓄势活跃 (按换手活跃度 60% + 适度动量 40% 综合优选)
    healthy_mom["filter_rank"] = healthy_mom["换手率"].rank(pct=True) * 0.6 + healthy_mom["20日涨幅"].rank(pct=True) * 0.4
    selected = healthy_mom.sort_values(by="filter_rank", ascending=False).head(MAX_TICK_CANDIDATES)
    return selected.reset_index(drop=True)

def _calc_hist_sweep_threshold(code: str, signal_date: str = None, market_cap: float = 0.0) -> tuple:
    """计算该股过去 5 个交易日的历史均额和合理封顶的大单门槛。优先从本地 astock.db 读取。"""
    avg_wan = 0.0
    # 1. 优先查本地 SQLite 数据库 (零网络依赖，防止反爬/断网)
    try:
        avg_wan = query_avg_amount_wan(code, signal_date=signal_date, n=5)
    except Exception as e:
        logger.debug("从本地库读取历史成交额失败 %s: %s", code, e)

    # 2. 本地缺失则 fallback 到外网 AkShare
    if avg_wan <= 0:
        try:
            from datetime import datetime as _dt, timedelta as _td
            import akshare as _ak
            end_dt = _dt.strptime(signal_date, "%Y%m%d") if signal_date else _dt.now()
            end_str = end_dt.strftime("%Y%m%d")
            start_str = (end_dt - _td(days=35)).strftime("%Y%m%d")
            df = _ak.stock_zh_a_hist(
                symbol=code, period="daily",
                start_date=start_str, end_date=end_str, adjust=""
            )
            if df is not None and not df.empty:
                # 若当天盘后运行，剔除信号日当天自身，取此前5日均额（防当日放量自我稀释）
                hist_df = df[df["日期"].astype(str).str.replace("-", "") < end_str]
                recent = hist_df.tail(5) if len(hist_df) >= 3 else df.tail(5)
                if not recent.empty:
                    avg_wan = float(recent["成交额"].astype(float).mean()) / 10000.0
        except Exception as e:
            logger.warning("网络获取历史均额失败 %s: %s", code, e)

    # 3. 终极兜底：绝不填 0！若依然为0，按流通市值反推日均额
    if avg_wan <= 0 and market_cap > 0:
        avg_wan = estimate_avg_amount_wan(market_cap)

    if avg_wan <= 0:
        return 0.0, 0.0

    # 动态门槛：按日均成交额的 0.15‰ 计算，但严格限制在合理上下界内（防止百亿成交股门槛飙到几百万）
    is_large = (market_cap >= 2e10) if market_cap > 0 else False
    min_cap, max_cap = (30.0, 100.0) if is_large else (15.0, 50.0)
    threshold = round(min(max(avg_wan * 0.0015, min_cap), max_cap), 2)
    return threshold, round(avg_wan, 1)



def screen_one(row: pd.Series, signal_date: str = None) -> dict:
    code = str(row["代码"]).zfill(6)
    name = row["名称"]
    mv_yi = round(row["流通市值"] / 1e8, 1)
    base = {
        "schema_version": "1.2",
        "代码": code,
        "名称": name,
        "流通市值": row["流通市值"],
        "流通市值(亿)": mv_yi,
        "收盘价": row["最新价"],
        "当日涨幅": round(row["当日涨幅"], 4),
        "20日涨幅": round(row["20日涨幅"], 4),
        "换手率": row["换手率"],
    }

    # ---- 预算历史门槛（单次 API 调用同时得到门槛和5日均额） ----
    hist_threshold_wan, avg_amount_wan_5d = _calc_hist_sweep_threshold(
        code, signal_date=signal_date, market_cap=float(row.get("流通市值", 0.0) or 0.0)
    )
    base["历史扫货门槛(万)"] = hist_threshold_wan
    base["5日均额(万)"]      = avg_amount_wan_5d


    # 传入流通市值，启用市值自适应大单扫货线 (小盘股20万，大盘股50万)
    analyzer = StockAdvancedAnalyzer(code, market_cap=row["流通市值"])
    if not analyzer.fetch_data():
        base.update({"状态": "获取分笔失败", "评分": -1})
        return base
    report: AnalyzerReport = analyzer.compute_score(hist_threshold_wan=hist_threshold_wan)
    vbp  = report.details["vbp"]
    aggr = report.details["aggression"]
    poc_high = vbp.get("poc_high")
    # POC brake condition
    if poc_high and row["最新价"] > poc_high * (1 + POC_DISTANCE_MAX):
        base.update({"状态": "偏离POC过高", "评分": -1, "POC上沿": poc_high})
        return base

    base.update({
        "状态": "ok",
        "评分": report.score,
        "POC密集区": vbp["poc_range"],
        "POC上沿": poc_high,
        "突破": "是" if vbp["is_breakout"] else "否",
        "主动买入比": round(aggr["aggression_ratio"], 4),
        "扫货次数": aggr["sweep_count"],
        "扫货金额(万)": aggr["sweep_amount_wan"],
        "扫货占比": round(aggr.get("sweep_ratio", 0.0), 4),
        "得分项": "+".join(report.details["parts"].keys()) or "-",
    })
    return base


def main(target_signal_date=None):
    # 交易日校验
    from utils.trading_calendar import is_trading_day, get_next_trading_day, get_prev_trading_day
    now = datetime.now()
    today_str = now.strftime("%Y%m%d")

    if target_signal_date:
        signal_date = str(target_signal_date).strip()
        exec_date = get_next_trading_day(signal_date)
    else:
        # 若在早盘集合竞价前 (09:15 之前) 补跑选股，全市场数据为昨日盘后切片，信号日应为上一交易日，执行日为今日
        if (now.hour < 9) or (now.hour == 9 and now.minute < 15):
            signal_date = get_prev_trading_day(today_str) if is_trading_day(today_str) else get_prev_trading_day(today_str)
            exec_date = today_str if is_trading_day(today_str) else get_next_trading_day(signal_date)
            logger.info("早盘开盘前运行选股：自动对齐信号日(昨日)=%s，竞价执行日(今日)=%s", signal_date, exec_date)
        else:
            if not is_trading_day(today_str):
                logger.info(f"非交易日 {today_str}，跳过选股结果保存")
                return
            signal_date = today_str
            exec_date = get_next_trading_day(today_str)

    logger.info("1. 抓取全市场行情并执行风格市值初筛 (%s)…", POOL_STYLE)
    universe = get_universe()
    if universe.empty:
        logger.warning("初筛池为空，退出选股流程")
        return
    logger.info("2. 执行市值自适应换手与动量筛选…")
    candidates = apply_daily_filters(universe)
    if candidates.empty:
        logger.warning("过滤后候选池为空，退出选股流程")
        return
    logger.info("3. 逐只分析日内分笔订单流（候选 %d 只）…", len(candidates))

    results = []
    completed = 0
    total = len(candidates)
    with ThreadPoolExecutor(max_workers=TICK_WORKERS) as pool:
        futures = {pool.submit(screen_one, row, signal_date): row["名称"] for _, row in candidates.iterrows()}
        for f in as_completed(futures):
            res = f.result()
            results.append(res)
            completed += 1
            if completed % 5 == 0 or completed == total:
                logger.info("   [分析进度 %d/%d] 已处理: %s (评分: %s, 状态: %s)", completed, total, res.get("名称"), res.get("评分"), res.get("状态"))

    if not results:
        logger.warning("分析结果为空，无有效候选标的")
        return
    df = pd.DataFrame(results)
    if df.empty or "状态" not in df.columns:
        logger.warning("无有效候选标的")
        return
    ok = df[df["状态"] == "ok"].sort_values("评分", ascending=False).reset_index(drop=True)
    if ok.empty:
        logger.warning("分析结果中无状态为 ok 的标的")
        return
    top25 = ok.head(25)

    script_dir = Path(__file__).resolve().parent
    # 1. 供次日竞价精准对接：watch_pool_{signal}_exec_{exec}.csv
    out_path = script_dir / f"watch_pool_{signal_date}_exec_{exec_date}.csv"
    top25.to_csv(out_path, index=False, encoding="utf-8-sig")

    # 2. 保持固定命名的 latest 观察池（供 API 和简易调用读取）
    latest_path = script_dir / "watch_pool_latest.csv"
    top25.to_csv(latest_path, index=False, encoding="utf-8-sig")

    # 3. 历史归档（按信号日归档）
    archive_dir = script_dir / "data" / "pool"
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive_path = archive_dir / f"watch_pool_{signal_date}.csv"
    top25.to_csv(archive_path, index=False, encoding="utf-8-sig")

    logger.info("=== T-1 选股完成，已保存执行文件至 %s，更新最新池至 %s，历史归档至 %s ===", out_path, latest_path, archive_path)
    cols = ["评分", "代码", "名称", "流通市值(亿)", "收盘价", "POC上沿", "突破", "主动买入比", "扫货金额(万)", "得分项"]
    logger.info("\n%s", top25[cols].head(15).to_string(index=False))


if __name__ == "__main__":
    date_arg = sys.argv[1].strip() if len(sys.argv) > 1 else None
    main(date_arg)
