"""每日跟踪看板：读取纸面交易账本，生成一个自包含的静态 HTML。

输出：src/data/report/dashboard.html（+ daily_stats.csv）
  - 每 T 日一行：可成交数、跳过数、胜率、等权平均净收益、强信号表现、中证1000 对比，
    以及账面收益（含一字跌停无法卖出）、复利累计净值、最大回撤
  - 累计收益曲线（全池 / 强信号 / 中证1000）
  - 竞价得分分档：看收益是否随得分单调递增
  - 因子 IC：每天对候选股算 因子值 与 净收益 的 Spearman 秩相关
  - 告警：竞价快照无效、跳过比例过高、有竞价文件却没结算

用法：python run_all.py report（tracker 结算后也会自动生成）
不依赖任何 CDN / JS 库，图表是内联 SVG，下载到本地直接用浏览器打开即可。
"""
import html
import math
import numbers
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from . import logger

DATA_DIR = Path(__file__).resolve().parent / "data"
TRADE_DIR = DATA_DIR / "trade"
LEDGER_PATH = TRADE_DIR / "paper_trading_ledger.csv"
REPORT_DIR = DATA_DIR / "report"

STRONG_SCORE = 75
MIN_DAYS = 30
SKIP_ALERT_RATIO = 0.2
MIN_IC_STOCKS = 5
BENCH_SYMBOL = "sh000852"
BENCH_NAME = "中证1000"
BUCKETS = [(0, 34, "0–34"), (35, 59, "35–59"), (60, 74, "60–74"), (75, 99, "75–99"), (100, 100, "100")]
FACTORS = ["竞价得分", "昨评分", "竞价高开%", "竞价金额(万)"]


def _num(s):
    return pd.to_numeric(s, errors="coerce")


def _rate(r) -> Optional[float]:
    r = pd.Series(r).dropna()
    return round(float((r > 0).mean() * 100), 1) if len(r) else None


def _mean(r) -> Optional[float]:
    r = pd.Series(r, dtype=float).dropna()
    return round(float(r.mean()), 2) if len(r) else None


# ---------------------------------------------------------------- 数据
def load_ledger(path=None) -> pd.DataFrame:
    p = Path(path or LEDGER_PATH)
    if not p.exists():
        return pd.DataFrame()
    df = pd.read_csv(p, dtype={"代码": str, "交易日期": str, "卖出日期": str})
    if df.empty:
        return df
    if "卖出日期" not in df.columns:
        logger.warning("检测到老口径账本（缺少'卖出日期'列），老口径数据不纳入统计: %s", p)
        return pd.DataFrame()
    df["代码"] = df["代码"].str.zfill(6)
    df["竞价得分"] = _num(df["竞价得分"]).fillna(0)
    df["扣费净收益率%"] = _num(df["扣费净收益率%"])
    df["_exec"] = df["可成交状态"].astype(str).str.startswith("可成交") & df["扣费净收益率%"].notna()
    # _book：所有已结算且算出收益的标的（含 T+1 一字跌停无法卖出的账面亏损），
    # 与 _exec（可成交）分开统计，避免幸存者偏差。
    df["_book"] = df["扣费净收益率%"].notna()
    df["_limit_down"] = df["可成交状态"].astype(str).str.startswith("T+1一字跌停")
    return df


def load_sniper(trade_dir=None) -> pd.DataFrame:
    p = Path(trade_dir or TRADE_DIR)
    frames = []
    seen_dates = set()

    # 1. 优先加载新命名口径：sniper_result_{signal_date}_exec_{trade_date}.csv
    for f in sorted(p.glob("sniper_result_*_exec_*.csv")):
        try:
            s = pd.read_csv(f, dtype={"代码": str})
        except Exception as e:
            logger.warning("读取 %s 失败: %s", f, e)
            continue
        if s.empty or "代码" not in s.columns:
            continue
        trade_date = f.stem.split("_exec_")[-1]
        s["交易日期"] = trade_date
        s["代码"] = s["代码"].str.zfill(6)
        if "数据有效" not in s.columns:
            s["数据有效"] = True
        frames.append(s)
        seen_dates.add(trade_date)

    # 2. 兼容回退老命名口径：sniper_result_{trade_date}.csv（排除 latest 及已在新口径中存在的日期）
    import re
    for f in sorted(p.glob("sniper_result_*.csv")):
        if "_exec_" in f.stem:
            continue
        m = re.match(r"^sniper_result_(\d{8})$", f.stem)
        if not m:
            continue
        trade_date = m.group(1)
        if trade_date in seen_dates:
            continue
        try:
            s = pd.read_csv(f, dtype={"代码": str})
        except Exception as e:
            logger.warning("读取老格式竞价文件 %s 失败: %s", f, e)
            continue
        if s.empty or "代码" not in s.columns:
            continue
        s["交易日期"] = trade_date
        s["代码"] = s["代码"].str.zfill(6)
        if "数据有效" not in s.columns:
            s["数据有效"] = True
        frames.append(s)
        seen_dates.add(trade_date)

    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def sniper_validity(sn: pd.DataFrame) -> Dict[str, bool]:
    if sn.empty or "数据有效" not in sn.columns:
        return {}
    ok = sn["数据有效"].astype(str).str.lower().isin(["true", "1"])
    return {d: bool(g.all()) for d, g in ok.groupby(sn["交易日期"])}


def fetch_benchmark(pairs) -> Dict[str, float]:
    """中证1000：T 日开盘 → T+1 日收盘。
    注意：策略在 T 日 09:32–09:36 按 VWAP 买入，基准从 T 日开盘起算，两者起点不同，
    是近似对比——日线数据取不到 T 日 09:32 的指数价，无法做到完全同区间。失败返回空 dict。"""
    try:
        import akshare as ak
        idx = ak.stock_zh_index_daily(symbol=BENCH_SYMBOL)
    except Exception as e:
        logger.warning("%s 指数获取失败，看板不显示基准对比: %s", BENCH_NAME, e)
        return {}
    idx = idx.copy()
    idx["d"] = pd.to_datetime(idx["date"]).dt.strftime("%Y%m%d")
    idx = idx.set_index("d")
    out = {}
    for t, t1 in pairs:
        if t in idx.index and t1 in idx.index:
            out[t] = round((float(idx.loc[t1, "close"]) / float(idx.loc[t, "open"]) - 1) * 100, 2)
    return out


# ---------------------------------------------------------------- 统计
def daily_stats(df: pd.DataFrame, bench: Optional[Dict[str, float]] = None) -> pd.DataFrame:
    if df.empty or "卖出日期" not in df.columns:
        if not df.empty and "卖出日期" not in df.columns:
            logger.warning("检测到老口径账本（缺少'卖出日期'列），已跳过每日统计")
        return pd.DataFrame()
    rows = []
    for d, g in df.groupby("交易日期", sort=True):
        ex = g[g["_exec"]]
        bk = g[g["_book"]]
        ld = g[g["_limit_down"]]
        r = ex["扣费净收益率%"]
        s = ex.loc[ex["竞价得分"] >= STRONG_SCORE, "扣费净收益率%"]
        bs = bk.loc[bk["竞价得分"] >= STRONG_SCORE, "扣费净收益率%"]
        rows.append({
            "T日": d, "卖出日": str(g["卖出日期"].iloc[0]),
            "候选": len(g), "可成交": len(ex), "跳过/未成交": len(g) - len(ex),
            "一字跌停数": len(ld),
            "无法成交率%": round((len(g) - len(ex)) / len(g) * 100, 1) if len(g) else None,
            "胜率%": _rate(r), "平均净收益%": _mean(r),
            "强信号数": len(s), "强信号胜率%": _rate(s), "强信号平均净收益%": _mean(s),
            "账面胜率%": _rate(bk["扣费净收益率%"]), "账面平均净收益%": _mean(bk["扣费净收益率%"]),
            "账面强信号平均净收益%": _mean(bs),
        })
    out = pd.DataFrame(rows)
    b = _num(out["T日"].map(bench or {}))
    out[f"{BENCH_NAME}%"] = b
    out["超额%"] = (_num(out["平均净收益%"]) - b).round(2)

    def _compound(series) -> pd.Series:
        # 累计 = 复利净值（每日收益连乘 -1），不是简单相加；
        # 相邻两天持仓有重叠，简单相加会高估。
        return ((1 + _num(series).fillna(0) / 100).cumprod() - 1) * 100

    out["累计%"] = _compound(out["平均净收益%"]).round(2)
    out["强信号累计%"] = _compound(out["强信号平均净收益%"]).round(2)
    out["账面累计%"] = _compound(out["账面平均净收益%"]).round(2)
    out[f"{BENCH_NAME}累计%"] = _compound(b).round(2) if b.notna().any() else float("nan")
    # 最大回撤：复利净值相对历史峰值的最大跌幅（按日滚动，最后一行即全程最大回撤）
    nav = 1 + _num(out["累计%"]) / 100
    out["最大回撤%"] = ((nav / nav.cummax() - 1) * 100).round(2)
    return out


def bucket_stats(df: pd.DataFrame) -> pd.DataFrame:
    ex = df[df["_exec"]]
    rows = []
    for lo, hi, label in BUCKETS:
        b = ex[(ex["竞价得分"] >= lo) & (ex["竞价得分"] <= hi)]
        r = b["扣费净收益率%"]
        daily = b.groupby("交易日期")["扣费净收益率%"].mean()
        rows.append({
            "得分分档": label, "笔数": len(b), "覆盖天数": int(daily.size),
            "胜率%": _rate(r), "平均净收益%": _mean(r),
            "中位数%": round(float(r.median()), 2) if len(r) else None,
            "按日平均%": _mean(daily),
        })
    return pd.DataFrame(rows)


def bucket_verdict(buckets: pd.DataFrame, n_days: int) -> str:
    vals = [v for v in buckets["按日平均%"] if v is not None and not pd.isna(v)]
    if n_days < MIN_DAYS:
        return f"样本仅 {n_days} 个交易日（需 ≥{MIN_DAYS}），分档结论暂不可靠。"
    if len(vals) < 3:
        return "有数据的分档太少，无法判断单调性。"
    if all(b >= a for a, b in zip(vals, vals[1:])):
        return "✅ 按日平均收益随得分单调递增，打分有区分度。"
    return "⚠️ 收益没有随得分单调递增，打分的区分度存疑。"


def _spearman(x: pd.Series, y: pd.Series) -> Optional[float]:
    m = x.notna() & y.notna()
    x, y = x[m].rank(), y[m].rank()
    if len(x) < MIN_IC_STOCKS or x.std() == 0 or y.std() == 0:
        return None
    return float(x.corr(y))


def factor_ic(df: pd.DataFrame, sn: pd.DataFrame) -> pd.DataFrame:
    ex = df[df["_exec"]].copy()
    extra = [c for c in FACTORS if c != "竞价得分" and not sn.empty and c in sn.columns]
    if extra:
        ex = ex.merge(sn[["交易日期", "代码"] + extra].drop_duplicates(["交易日期", "代码"]),
                      on=["交易日期", "代码"], how="left")
    rows = []
    for fac in FACTORS:
        if fac not in ex.columns:
            continue
        ics = []
        for _, g in ex.groupby("交易日期"):
            ic = _spearman(_num(g[fac]), g["扣费净收益率%"])
            if ic is not None:
                ics.append(ic)
        s = pd.Series(ics, dtype=float)
        rows.append({
            "因子": fac, "有效天数": len(s),
            "平均IC": round(float(s.mean()), 3) if len(s) else None,
            "IC>0占比%": round(float((s > 0).mean() * 100), 1) if len(s) else None,
            "ICIR": round(float(s.mean() / s.std()), 2) if len(s) >= 2 and s.std() > 0 else None,
        })
    return pd.DataFrame(rows)


def build_alerts(daily: pd.DataFrame, validity: Dict[str, bool], ledger_dates, sn: pd.DataFrame = None) -> List[str]:
    out = []
    # 逐股无效计数：单股时间戳无效的标的已排除出打分与结算，告警要说清数量和影响
    invalid_counts = {}
    if sn is not None and not sn.empty and "数据有效" in sn.columns:
        ok = sn["数据有效"].astype(str).str.lower().isin(["true", "1"])
        invalid_counts = {d: int((~ok[sn["交易日期"] == d]).sum()) for d in sn["交易日期"].unique()}
    for d, ok in sorted(validity.items()):
        if not ok:
            n = invalid_counts.get(d, 0)
            out.append(f"{d}：竞价快照有效率不足：{n} 只标的单股时间戳无效，已排除出打分与结算；其余标的正常结算。")
    ledger_dates = set(ledger_dates)
    last = max(ledger_dates) if ledger_dates else ""
    for d, ok in sorted(validity.items()):
        if ok and d not in ledger_dates and d < last:
            out.append(f"{d}：有竞价结果文件，但账本里没有结算记录，请补跑 `python run_all.py tracker {d}`。")
    for _, r in daily.iterrows():
        if r["候选"] and r["跳过/未成交"] / r["候选"] > SKIP_ALERT_RATIO:
            out.append(f"{r['T日']}：{r['跳过/未成交']}/{r['候选']} 只跳过或未成交，"
                       f"超过 {int(SKIP_ALERT_RATIO * 100)}%，请查 tracker 日志。")
    return out


# ---------------------------------------------------------------- 渲染
CSS = """
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#212529;font-size:14px}main{max-width:1100px;margin:0 auto;padding:20px}
h1{font-size:22px;margin:4px 0}h2{font-size:16px;margin:28px 0 10px}.muted{color:#868e96}
.card{background:#fff;border:1px solid #e9ecef;border-radius:10px;padding:14px 16px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-top:14px}
.k{font-size:12px;color:#868e96}.v{font-size:22px;font-weight:600;margin-top:4px}
.up{color:#e03131}.down{color:#2f9e44}.banner{background:#fff4e6;border:1px solid #ffd8a8;color:#d9480f;
border-radius:10px;padding:10px 14px;margin-top:14px}.alerts li{margin:4px 0}
details{margin-top:12px}summary{cursor:pointer;color:#495057}details ul{margin:8px 0 0;padding-left:20px;line-height:1.7}
.tw{overflow-x:auto;background:#fff;border:1px solid #e9ecef;border-radius:10px}
table{border-collapse:collapse;width:100%;white-space:nowrap}th,td{padding:7px 10px;border-bottom:1px solid #f1f3f5;text-align:left}
th{background:#f8f9fa;font-weight:600;font-size:12px;color:#495057;position:sticky;top:0}td.num{text-align:right;font-variant-numeric:tabular-nums}
td.na{color:#ced4da;text-align:right}.chart{width:100%;height:auto}.grid{stroke:#f1f3f5}.zero{stroke:#adb5bd;stroke-dasharray:4 3}
.tick{font-size:11px;fill:#868e96}.legend{display:flex;gap:16px;margin:6px 0 0 4px;font-size:12px;color:#495057}
.legend i{display:inline-block;width:12px;height:3px;margin-right:6px;vertical-align:middle}
"""

SIGNED = {"平均净收益%", "强信号平均净收益%", "账面平均净收益%", "账面强信号平均净收益%",
          f"{BENCH_NAME}%", "超额%", "累计%", "强信号累计%", "账面累计%", "最大回撤%",
          f"{BENCH_NAME}累计%", "中位数%", "按日平均%", "平均IC", "ICIR"}
DEC3 = {"平均IC"}


def _is_na(v) -> bool:
    return v is None or (isinstance(v, numbers.Number) and not isinstance(v, bool) and pd.isna(v))


def _cell(v, signed: bool, dec: int) -> str:
    if _is_na(v):
        return '<td class="na">–</td>'
    if isinstance(v, numbers.Number) and not isinstance(v, bool):
        v = float(v)
        if signed:
            cls = "up" if v > 0 else ("down" if v < 0 else "")
            return f'<td class="num {cls}">{v:+.{dec}f}</td>'
        return f'<td class="num">{int(v) if v.is_integer() else f"{v:.{dec}f}"}</td>'
    return f"<td>{html.escape(str(v))}</td>"


def _table(df: pd.DataFrame) -> str:
    if df is None or df.empty:
        return '<p class="muted">暂无数据</p>'
    head = "".join(f"<th>{html.escape(str(c))}</th>" for c in df.columns)
    body = "".join(
        "<tr>" + "".join(_cell(r[c], c in SIGNED, 3 if c in DEC3 else 2) for c in df.columns) + "</tr>"
        for _, r in df.iterrows())
    return f'<div class="tw"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _svg_chart(labels: List[str], series) -> str:
    vals = [v for _, ys, _ in series for v in ys if not _is_na(v)]
    if not labels or not vals:
        return '<p class="muted">暂无数据</p>'
    W, H, PL, PR, PT, PB = 760, 260, 52, 16, 14, 34
    lo, hi = min(vals + [0.0]), max(vals + [0.0])
    if hi - lo < 1e-9:
        hi = lo + 1
    pad = (hi - lo) * 0.1
    lo, hi = lo - pad, hi + pad
    n = len(labels)

    def x(i):
        return PL + (W - PL - PR) * (i / (n - 1) if n > 1 else 0.5)

    def y(v):
        return PT + (H - PT - PB) * (hi - v) / (hi - lo)

    p = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" aria-label="累计收益曲线">']
    for k in range(5):
        v = lo + (hi - lo) * k / 4
        p.append(f'<line x1="{PL}" x2="{W - PR}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                 f'<text x="{PL - 6}" y="{y(v) + 4:.1f}" class="tick" text-anchor="end">{v:.1f}%</text>')
    p.append(f'<line x1="{PL}" x2="{W - PR}" y1="{y(0):.1f}" y2="{y(0):.1f}" class="zero"/>')
    step = max(1, math.ceil(n / 8))
    for i in range(0, n, step):
        lab = labels[i]
        p.append(f'<text x="{x(i):.1f}" y="{H - 12}" class="tick" text-anchor="middle">{lab[4:6]}-{lab[6:8]}</text>')
    for _, ys, color in series:
        pts = [(x(i), y(float(v))) for i, v in enumerate(ys) if not _is_na(v)]
        if len(pts) > 1:
            pl = " ".join(f"{a:.1f},{b:.1f}" for a, b in pts)
            p.append(f'<polyline points="{pl}" fill="none" stroke="{color}" stroke-width="2"/>')
        for a, b in pts:
            p.append(f'<circle cx="{a:.1f}" cy="{b:.1f}" r="3" fill="{color}"/>')
    p.append("</svg>")
    legend = "".join(f'<span><i style="background:{c}"></i>{html.escape(nm)}</span>' for nm, _, c in series)
    return "".join(p) + f'<div class="legend">{legend}</div>'


def _card(label: str, value, signed=False, suffix="%") -> str:
    if _is_na(value):
        txt, cls = "–", ""
    elif signed:
        txt, cls = f"{value:+.2f}{suffix}", ("up" if value > 0 else "down" if value < 0 else "")
    else:
        txt, cls = (f"{value:g}{suffix}" if suffix else f"{value:g}"), ""
    return f'<div class="card"><div class="k">{html.escape(label)}</div><div class="v {cls}">{txt}</div></div>'


def render_html(daily, buckets, verdict, ic, alerts, summary, cost_bps, generated_at) -> str:
    n_days = summary.get("交易日数", 0)
    cards = "".join([
        _card("交易日数", n_days, suffix=""),
        _card("可成交笔数", summary.get("可成交笔数"), suffix=""),
        _card("全池胜率", summary.get("全池胜率%")),
        _card("全池日均净收益", summary.get("全池日均净收益%"), signed=True),
        _card("强信号日均净收益", summary.get("强信号日均净收益%"), signed=True),
        _card("全池累计", summary.get("累计%"), signed=True),
        _card("账面累计", summary.get("账面累计%"), signed=True),
        _card("最大回撤", summary.get("最大回撤%"), signed=True),
        _card(f"相对{BENCH_NAME}累计超额", summary.get("累计超额%"), signed=True),
    ])
    banner = (f'<div class="banner">样本仅 {n_days} 个交易日，至少攒够 {MIN_DAYS} 个交易日再判断策略好坏。'
              f'在此之前不建议投入实盘资金。</div>' if n_days < MIN_DAYS else "")
    alert_html = ("<ul class='alerts'>" + "".join(f"<li>{html.escape(a)}</li>" for a in alerts) + "</ul>"
                  if alerts else '<p class="muted">没有告警。</p>')
    chart = '<p class="muted">暂无数据</p>'
    if not daily.empty:
        series = [("全池累计%", list(daily["累计%"]), "#1c7ed6"),
                  ("强信号累计%", list(daily["强信号累计%"]), "#f08c00")]
        if daily[f"{BENCH_NAME}%"].notna().any():
            series.append((f"{BENCH_NAME}累计%", list(daily[f"{BENCH_NAME}累计%"]), "#868e96"))
        chart = f'<div class="card">{_svg_chart(list(daily["T日"]), series)}</div>'
    daily_view = daily.iloc[::-1].head(60) if not daily.empty else daily
    cost = f"{cost_bps:g}" if not _is_na(cost_bps) else "约 25"
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>a_share_quant 纸面交易跟踪看板</title>
<style>{CSS}</style></head><body><main>
<h1>a_share_quant 纸面交易跟踪看板</h1>
<div class="muted">更新于 {html.escape(generated_at)} · 每天 16:00 结算后自动更新</div>
<details><summary>这是什么、怎么看</summary><ul>
<li><b>口径：</b>每个 T 日按 09:25 竞价得分选出候选股，T 日 09:32–09:36 按 VWAP 买入，T+1 日收盘卖出；收益已扣 {cost}bps 交易成本。</li>
<li><b>每日收益</b> = 当天所有可成交标的的等权平均；<b>账面收益</b> = 含 T+1 一字跌停无法卖出在内的全部已结算标的（看真实回撤，别只看可成交的）。<b>累计</b> = 复利净值（每日收益连乘 -1），不是简单相加；<b>最大回撤</b> = 复利净值相对历史峰值的最大跌幅。强信号指竞价得分 ≥{STRONG_SCORE}。</li>
<li><b>{BENCH_NAME}</b>：同期 T 日开盘 → T+1 日收盘的指数涨跌，用来判断是不是只是跟着大盘涨跌。注意策略买入在 T 日 09:32–09:36 VWAP，与基准的 T 日开盘起点不同，是近似对比。</li>
<li><b>得分分档：</b>好的打分应该让高分档的「按日平均」收益更高。</li>
<li><b>因子 IC：</b>每天对可成交的候选股计算 因子值 与 净收益 的 Spearman 秩相关（≥{MIN_IC_STOCKS} 只才算）。平均 IC 长期 &gt; 0.03 且 IC&gt;0 占比 &gt; 55% 才算有用。</li>
<li>红色为正、绿色为负（A 股习惯）。原始明细见 <code>src/data/trade/paper_trading_ledger.csv</code>。</li>
</ul></details>
{banner}
<div class="cards">{cards}</div>
<h2>告警</h2>{alert_html}
<h2>累计收益</h2>{chart}
<h2>得分分档</h2><p class="muted">{html.escape(verdict)}</p>{_table(buckets)}
<h2>因子 IC</h2>{_table(ic)}
<h2>每日明细（最近 60 个交易日，新的在上）</h2>{_table(daily_view)}
</main></body></html>"""


def build_dashboard(with_benchmark: bool = True, ledger_path=None, trade_dir=None, out_path=None) -> Path:
    df = load_ledger(ledger_path)
    sn = load_sniper(trade_dir)
    validity = sniper_validity(sn)
    out = Path(out_path or (REPORT_DIR / "dashboard.html"))
    out.parent.mkdir(parents=True, exist_ok=True)

    summary: dict = {"交易日数": 0}
    cost_bps = float("nan")
    if df.empty or "卖出日期" not in df.columns:
        if not df.empty and "卖出日期" not in df.columns:
            logger.warning("检测到老口径账本，已跳过基准对比与统计")
        daily, buckets, ic, ledger_dates = pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), []
        verdict = ""
    else:
        bench = {}
        if with_benchmark:
            if "卖出日期" in df.columns:
                pairs = list(df[["交易日期", "卖出日期"]].drop_duplicates().itertuples(index=False, name=None))
                bench = fetch_benchmark(pairs)
            else:
                logger.warning("检测到老口径账本，已跳过基准对比")
        daily = daily_stats(df, bench)
        buckets = bucket_stats(df)
        ic = factor_ic(df, sn)
        ledger_dates = list(df["交易日期"].unique())
        verdict = bucket_verdict(buckets, len(daily))
        ex = df[df["_exec"]]
        bench_cum = daily[f"{BENCH_NAME}累计%"].dropna()
        summary = {
            "交易日数": len(daily),
            "可成交笔数": int(len(ex)),
            "全池胜率%": _rate(ex["扣费净收益率%"]),
            "全池日均净收益%": _mean(_num(daily["平均净收益%"])),
            "强信号日均净收益%": _mean(_num(daily["强信号平均净收益%"])),
            "累计%": float(daily["累计%"].iloc[-1]),
            "账面累计%": float(daily["账面累计%"].iloc[-1]),
            "最大回撤%": float(daily["最大回撤%"].iloc[-1]),
            # 累计超额 = 复利累计之差（策略累计 − 基准累计），不再是每日超额简单相加
            "累计超额%": round(float(daily["累计%"].iloc[-1] - bench_cum.iloc[-1]), 2) if len(bench_cum) else None,
        }
        if "交易成本(bps)" in df.columns:
            cost_bps = float(_num(df["交易成本(bps)"]).median())
    alerts = build_alerts(daily, validity, ledger_dates, sn)
    text = render_html(daily, buckets, verdict, ic, alerts, summary, cost_bps,
                       datetime.now().strftime("%Y-%m-%d %H:%M"))
    out.write_text(text, encoding="utf-8")
    if not daily.empty:
        daily.to_csv(out.with_name("daily_stats.csv"), index=False, encoding="utf-8-sig")
    logger.info("跟踪看板已生成: %s（%d 个交易日，%d 条告警）", out, summary["交易日数"], len(alerts))
    return out


def main():
    print(build_dashboard())


if __name__ == "__main__":
    main()