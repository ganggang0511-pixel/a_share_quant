import pathlib
import pandas as pd
import backtrader as bt
import akshare as ak
from datetime import datetime

import sys

# ---------- 配置 ----------
PROJECT_ROOT = pathlib.Path(__file__).resolve().parent
POOL_ROOT = PROJECT_ROOT / "src" / "data" / "pool"
LATEST_POOL_PATH = PROJECT_ROOT / "src" / "watch_pool_latest.csv"

# 查找待回测的池子文件
if len(sys.argv) > 1 and sys.argv[1].strip():
    target_date = sys.argv[1].strip()
    POOL_PATH = POOL_ROOT / f"watch_pool_{target_date}.csv"
    if not POOL_PATH.exists():
        POOL_PATH = pathlib.Path(sys.argv[1].strip())
else:
    # 优先找按日期归档的最新池子
    dated_files = sorted(POOL_ROOT.glob("watch_pool_*.csv")) if POOL_ROOT.exists() else []
    if dated_files:
        POOL_PATH = dated_files[-1]
    elif LATEST_POOL_PATH.exists():
        POOL_PATH = LATEST_POOL_PATH
    else:
        raise FileNotFoundError(f"未找到可回测的股票池文件。请先运行 'python run_all.py screener' 生成池子。")

print(f"正在加载股票池: {POOL_PATH.name}")

# 读取池子
pool_df = pd.read_csv(POOL_PATH, encoding="utf-8-sig")
# 只保留满足集合竞价得分阈值的标的（若已有该列）
if "竞价得分" in pool_df.columns:
    candidates = pool_df[pool_df["竞价得分"] >= 75]
else:
    candidates = pool_df

# ------------------- 简单策略 -------------------
class BuyOpenClose(bt.SignalStrategy):
    def __init__(self):
        self.entry_price = {}

    def next(self):
        # 只在回测日买入（即数据的第一根K线对应的日期）
        today = self.datas[0].datetime.date(0)
        for data in self.datas:
            if data.datetime.date(0) != today:
                continue
            # 只买一次
            if data._name not in self.entry_price:
                self.buy(data=data, size=1)
                self.entry_price[data._name] = data.open[0]

    def notify_trade(self, trade):
        # 收盘平仓
        if trade.isclosed:
            self.close(trade.data)

# ------------------- Cerebro -------------------
cerebro = bt.Cerebro()
cerebro.broker.setcash(1_000_000)
cerebro.addstrategy(BuyOpenClose)

# 为每只候选股票加载日线数据（复权后）
for _, row in candidates.iterrows():
    code = str(row["代码"]).zfill(6)
    symbol = ("sh" if code.startswith("6") else "sz") + code
    df = ak.stock_zh_a_daily(symbol=symbol, adjust="qfq")
    if df is None or df.empty:
        continue
    # backtrader 需要 datetime 索引
    df_bt = bt.feeds.PandasData(
        dataname=df,
        name=symbol,
        datetime=0,
        open=2,
        high=3,
        low=4,
        close=5,
        volume=6,
    )
    cerebro.adddata(df_bt)

print(f"开始回测股票池 {POOL_PATH.name}（共 {len(candidates)} 只标的）")
result = cerebro.run()
final_val = cerebro.broker.getvalue()
print(f"回测结束，最终本金: {final_val:,.0f}，收益率 {(final_val-1_000_000)/1_000_000:.2%}")
# 若想看图，取消下一行注释（需要 matplotlib）
# cerebro.plot(style="candlestick")
