import logging
import time
from dataclasses import dataclass
from typing import Dict, Tuple, List, Any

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
    def analyze_aggression(self) -> AggressionResult:
        df = self.tick_df.copy()
        # 成交金额(万元) = price * volume * 0.01 (因为 volume is in 手, price in 元)
        df["成交金额_万"] = df[PRICE_COL] * df[VOL_COL] * 0.01
        active_buy = df[df[SIDE_COL] == "买盘"]
        active_sell = df[df[SIDE_COL] == "卖盘"]
        total_active_vol = active_buy[VOL_COL].sum() + active_sell[VOL_COL].sum()
        aggression_ratio = float(active_buy[VOL_COL].sum() / total_active_vol) if total_active_vol > 0 else 0.5
        # 市值自适应大单扫货门槛：>=200亿使用大盘阈值(50万)，<200亿使用中小盘阈值(20万)
        is_large = (self.market_cap >= 2e10) if self.market_cap > 0 else False
        sweep_threshold = SWEEP_MIN_AMOUNT_WAN_LARGE if is_large else SWEEP_MIN_AMOUNT_WAN_SMALL
        sweep_orders = active_buy[active_buy["成交金额_万"] >= sweep_threshold]
        return AggressionResult(
            aggression_ratio=aggression_ratio,
            sweep_volume=int(sweep_orders[VOL_COL].sum()),
            sweep_count=int(len(sweep_orders)),
            sweep_amount_wan=round(float(sweep_orders["成交金额_万"].sum()), 2),
        )

    # ---------- Split detection ----------
    def detect_splits(self) -> int:
        df = self.tick_df.copy()
        # 把时间字符串中的非数字去掉，只保留 HHMMSS 前六位
        df["time_sec"] = df[TIME_COL].astype(str).str.replace(r"\D", "", regex=True).str[:6]
        splits = df.groupby(["time_sec", SIDE_COL], observed=True).size()
        # 只统计同秒同方向出现 >=3 笔的情况
        return int((splits >= 3).sum())

    # ---------- Scoring ----------
    def compute_score(self) -> AnalyzerReport:
        vbp = self.analyze_vbp()
        sens = self.analyze_sensitivity()
        aggr = self.analyze_aggression()
        splits = self.detect_splits()

        score = 0
        parts = {}
        if vbp.is_breakout:
            score += 30
            parts["突破POC"] = 30
        if aggr.aggression_ratio > 0.55:
            score += 25
            parts["主动买入强"] = 25
        if aggr.sweep_count >= 5:
            score += 25
            parts["大单扫货活跃"] = 25
        if sens > 2.0:
            score += 20
            parts["轻装筹码"] = 20

        details = {
            "vbp": vbp.__dict__,
            "sensitivity": sens,
            "aggression": aggr.__dict__,
            "splits": splits,
            "parts": parts,
        }
        return AnalyzerReport(score=score, details=details)
