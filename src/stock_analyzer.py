import logging
import time
from dataclasses import dataclass
from typing import Dict, Tuple, List, Any
import os

import akshare as ak
import pandas as pd
import numpy as np
from tenacity import retry, stop_after_attempt, wait_exponential

from . import cfg, logger

# Column name constants (compatible with AkShare output)
VOL_COL = "成交量"      # 手
PRICE_COL = "成交价格"
TIME_COL = "成交时间"
SIDE_COL = "性质"
SWEEP_MIN_AMOUNT_WAN_SMALL = cfg.get("SWEEP_MIN_AMOUNT_WAN_SMALL", 20.0)  # 中小盘：20万
SWEEP_MIN_AMOUNT_WAN_LARGE = cfg.get("SWEEP_MIN_AMOUNT_WAN_LARGE", 50.0)  # 大盘股：50万

@dataclass
class VBPResult:
    poc_range: str
    is_breakout: bool
    concentration: float
    flat: bool
    poc_low: float
    poc_high: float

@dataclass
class AggressionResult:
    aggression_ratio: float
    sweep_volume: int
    sweep_count: int
    sweep_amount_wan: float
    sweep_ratio: float = 0.0  # 大单扫货成交额占总买盘成交额的比例

@dataclass
class AnalyzerReport:
    score: int
    details: Dict[str, Any]

# ---------- Helper ----------
def _normalize_tx_symbol(symbol: str) -> str:
    s = str(symbol).strip().lower()
    if s.startswith(("sh", "sz", "bj")):
        return s
    return ("sh" if s.startswith("6") else "sz") + s

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=5))
def _fetch_tick_data(symbol: str) -> pd.DataFrame:
    """Robust fetch of tick data with retry.

    Args:
        symbol: A-share ticker, e.g. "000001" or "sz000001".
    Returns:
        DataFrame with raw tick rows.
    Raises:
        Exception if all retries fail.
    """
    tx_symbol = _normalize_tx_symbol(symbol)
    df = ak.stock_zh_a_tick_tx_js(symbol=tx_symbol)
    if df is None or df.empty:
        raise ValueError(f"Empty tick data for {tx_symbol}")
    return df.reset_index(drop=True)

# ---------- Analyzer ----------
class StockAdvancedAnalyzer:
    """Analyze a single A‑share based on tick‑level order flow.

    The class is deliberately **stateless** aside from the loaded DataFrame, which makes it safe for
    parallel execution.
    """

    def __init__(self, symbol: str, market_cap: float = 0.0):
        self.symbol = symbol
        self.market_cap = market_cap
        self.tick_df: pd.DataFrame | None = None

    def fetch_data(self) -> bool:
        """Fetch tick data and store it locally.

        Returns
        -------
        bool
            ``True`` if data was successfully retrieved, ``False`` otherwise.
        """
        try:
            self.tick_df = _fetch_tick_data(self.symbol)
            return True
        except Exception as e:
            logger.warning("Failed to fetch tick data for %s: %s", self.symbol, e)
            return False

    # ---------- VBP ----------
    def analyze_vbp(self, bins: int = 20) -> VBPResult:
        df = self.tick_df
        if df is None or df.empty:
            return VBPResult("无数据", False, 0.0, True, 0.0, 0.0)

        price_min, price_max = df[PRICE_COL].min(), df[PRICE_COL].max()
        last_price = df[PRICE_COL].iloc[-1]
        total_vol = df[VOL_COL].sum()

        # Edge cases: flat price or zero volume
        if price_min == price_max or total_vol <= 0:
            return VBPResult(f"{price_min:.2f}(全天一价)", False, 1.0, True, price_min, price_min)

        df = df.copy()
        df["price_bin"] = pd.cut(df[PRICE_COL], bins=bins)
        vbp = df.groupby("price_bin", observed=True)[VOL_COL].sum()
        poc_bin = vbp.idxmax()
        return VBPResult(
            poc_range=f"{poc_bin.left:.2f} ~ {poc_bin.right:.2f}",
            is_breakout=bool(last_price > poc_bin.right),
            concentration=float(vbp.max() / total_vol),
            flat=False,
            poc_low=float(poc_bin.left),
            poc_high=float(poc_bin.right),
        )

    # ---------- Sensitivity ----------
    def analyze_sensitivity(self) -> float:
        df = self.tick_df
        if df is None or len(df) < 2:
            return 0.0
        # Relative price change (percentage) per tick
        pct_diff = (df[PRICE_COL].diff().abs() / df[PRICE_COL].shift(1)).fillna(0)
        total_pct_move = pct_diff.sum()
        total_volume = df[VOL_COL].sum()
        if total_volume <= 0:
            return 0.0
        # Scale to make the number easier to interpret
        return float((total_pct_move / total_volume) * 1_000_000)

    # ---------- Aggression ----------
    def analyze_aggression(self, hist_threshold_wan: float = 0.0) -> AggressionResult:
        """计算主动买盘侵略性与大单扫货指标。

        Parameters
        ----------
        hist_threshold_wan : float
            历史5日单笔成交额95分位门槛（万元），由 T-1 选股时预算并写入池子文件。
            若为 0，则退回市值自适应固定门槛（中小盘20万，大盘50万）。

        sweep_ratio 口径（方法一）
        --------------------------
        超过 hist_threshold_wan 的买盘成交额之和 / 总买盘成交额
        - 门槛来自该股历史5日数据，不受当天分位数"必然≈5%"的影响
        - 数值越高，说明今日相对历史水平有异常大单堆积
        """
        df = self.tick_df.copy()
        # 成交金额(万元) = price * volume * 0.01 (volume 单位：手，price 单位：元)
        df["成交金额_万"] = df[PRICE_COL] * df[VOL_COL] * 0.01
        active_buy  = df[df[SIDE_COL] == "买盘"]
        active_sell = df[df[SIDE_COL] == "卖盘"]

        total_active_vol = active_buy[VOL_COL].sum() + active_sell[VOL_COL].sum()
        aggression_ratio = (
            float(active_buy[VOL_COL].sum() / total_active_vol)
            if total_active_vol > 0 else 0.5
        )

        # ---- 固定门槛：旧口径，用于 sweep_count / sweep_amount_wan ----
        is_large = (self.market_cap >= 2e10) if self.market_cap > 0 else False
        fixed_threshold = SWEEP_MIN_AMOUNT_WAN_LARGE if is_large else SWEEP_MIN_AMOUNT_WAN_SMALL
        sweep_orders     = active_buy[active_buy["成交金额_万"] >= fixed_threshold]
        sweep_amt        = float(sweep_orders["成交金额_万"].sum())

        # ---- sweep_ratio：历史门槛 + 金额占比 ----
        # 优先使用外部传入的历史5日95分位门槛；
        # fallback：如果没有历史门槛，退到固定门槛（行为与旧版一致，但口径统一为金额占比）
        threshold = hist_threshold_wan if hist_threshold_wan > 0 else fixed_threshold
        total_buy_amt = float(active_buy["成交金额_万"].sum())
        if total_buy_amt > 0:
            sweep_above_hist = float(
                active_buy.loc[active_buy["成交金额_万"] >= threshold, "成交金额_万"].sum()
            )
            sweep_ratio = sweep_above_hist / total_buy_amt
        else:
            sweep_ratio = 0.0

        return AggressionResult(
            aggression_ratio=aggression_ratio,
            sweep_volume=int(sweep_orders[VOL_COL].sum()),
            sweep_count=int(len(sweep_orders)),
            sweep_amount_wan=round(sweep_amt, 2),
            sweep_ratio=round(sweep_ratio, 4),
        )

    # ---------- Split detection (注：3秒聚合快照下仅供参考) ----------
    def detect_splits(self) -> int:
        df = self.tick_df.copy()
        df["time_sec"] = df[TIME_COL].astype(str).str.replace(r"\D", "", regex=True).str[:6]
        splits = df.groupby(["time_sec", SIDE_COL], observed=True).size()
        return int((splits >= 3).sum())

    # ---------- 严谨量化评分体系 (摒弃白送分与量纲偏误) ----------
    def compute_score(self, hist_threshold_wan: float = 0.0) -> AnalyzerReport:
        vbp    = self.analyze_vbp()
        sens   = self.analyze_sensitivity()
        aggr   = self.analyze_aggression(hist_threshold_wan=hist_threshold_wan)
        splits = self.detect_splits()

        score = 0
        parts = {}

        # 1. POC 突破与筹码沉淀结构 (满分 40分)
        # 1.1 价格突破昨日密集峰 (25分)
        if vbp.is_breakout:
            score += 25
            parts["突破POC上沿"] = 25
        # 1.2 POC筹码集中度 (15分)：密集峰成交量占全天成交量 >= 15% 说明沉淀坚实
        if vbp.concentration >= 0.15:
            score += 15
            parts["POC筹码密集沉淀"] = 15
        elif vbp.concentration >= 0.10:
            score += 8
            parts["POC筹码一般密集"] = 8

        # 2. 真实大单扫货强度 (满分 30分，按大单扫货金额占总买盘比例，拒绝次数虚高)
        if aggr.sweep_ratio >= 0.20:
            score += 30
            parts["大单扫货占比极高(>=20%)"] = 30
        elif aggr.sweep_ratio >= 0.12:
            score += 20
            parts["大单扫货占比良好(>=12%)"] = 20
        elif aggr.sweep_ratio >= 0.06:
            score += 10
            parts["大单扫货有一定活跃(>=6%)"] = 10

        # 3. 主动买盘侵略性 (满分 30分)
        if aggr.aggression_ratio >= 0.58:
            score += 30
            parts["主动买盘压倒性优势(>=58%)"] = 30
        elif aggr.aggression_ratio >= 0.52:
            score += 20
            parts["主动买盘占优(>=52%)"] = 20
        elif aggr.aggression_ratio >= 0.48:
            score += 10
            parts["主动买盘中性偏强"] = 10

        details = {
            "vbp": vbp.__dict__,
            "sensitivity": sens,
            "aggression": aggr.__dict__,
            "splits": splits,
            "parts": parts,
        }
        return AnalyzerReport(score=score, details=details)
