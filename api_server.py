# -*- coding: utf-8 -*-
"""
A股量化微观订单流 & 竞价狙击微服务 (FastAPI / Agent Tool Server)
可供 OpenClaw、AgentScope、Dify、Coze 或自定义 Python 脚本作为 Tool / Action 远程调用。
"""

import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any

from fastapi import FastAPI, BackgroundTasks, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import pandas as pd

# 确保项目根目录在 sys.path 中
project_root = Path(__file__).resolve().parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from src.auction_sniper import evaluate_auction_pool
from src.watch_pool_builder import main as run_screener_core
from src.stock_analyzer import StockAdvancedAnalyzer

app = FastAPI(
    title="A-Share Quant Engine Microservice",
    description="A股盘后微观订单流选股、POC密集峰识别、09:25集合竞价狙击与历史回测微服务",
    version="1.0.0"
)

# 允许跨域（方便 Web 前端、Dify、Coze 插件直接请求）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------- 状态跟踪 ----------
_screener_lock = threading.Lock()
_screener_state = {
    "is_running": False,
    "last_run_time": None,
    "last_status": "idle",
    "message": "服务就绪"
}

# ---------- Pydantic 响应模型 ----------
class SnipeResultItem(BaseModel):
    代码: str = Field(..., description="6位股票代码")
    名称: str = Field(..., description="股票简称")
    昨评分: float = Field(..., description="T-1日订单流综合评分")
    昨日POC上沿: float = Field(..., description="昨日筹码密集峰上沿价格")
    开盘价: float = Field(..., description="今日09:25开盘价")
    竞价高开_pct: float = Field(..., alias="竞价高开%", description="竞价涨跌幅%")
    竞价金额_万: float = Field(..., alias="竞价金额(万)", description="集合竞价成交额(万元)")
    竞价判定: str = Field(..., description="触发的信号标签组合")
    竞价得分: int = Field(..., description="竞价量化评分 (>=75 为强信号)")

class SnipeResponse(BaseModel):
    timestamp: str
    total_evaluated: int
    strong_signal_count: int
    strong_signals: List[Dict[str, Any]]
    all_rankings: List[Dict[str, Any]]

# ---------- 核心 API 端点 ----------

@app.get("/", summary="服务健康检查与状态概览")
def root():
    return {
        "service": "A-Share Quant Engine Microservice",
        "status": "online",
        "current_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "endpoints": {
            "GET /api/snipe": "获取今日 09:25 集合竞价决断排名（得分>=75 为强买点）",
            "GET /api/pool/latest": "获取最新 T-1 候选股票池（POC上沿、主动买入比、大单扫货等）",
            "GET /api/pool/history": "获取已归档的历史股票池日期列表",
            "POST /api/screen": "触发盘后全市场选股与分笔订单流分析（异步后台执行）",
            "GET /api/screen/status": "查询盘后选股任务运行状态",
            "GET /api/stock/{code}": "实时分析单只股票的日内订单流与 POC 筹码密集峰",
        },
        "docs_url": "/docs"
    }

@app.get("/api/snipe", summary="09:25 集合竞价狙击决断 (Agent 核心工具)")
def api_snipe(pool_date: Optional[str] = Query(None, description="指定历史池日期(如 20261011)，默认读取最新池")):
    """
    智能体（OpenClaw/AgentScope）可直接调用的集合竞价狙击工具：
    - 秒级抓取池内所有股票腾讯 09:25 开盘快照
    - 验证三大决断：开在 POC 上沿、金额抢筹达标、良性高开区间
    - 评分 >= 75 即为确定性强买点
    """
    target_pool = None
    if pool_date:
        history_path = project_root / "src" / "data" / "pool" / f"watch_pool_{pool_date}.csv"
        if not history_path.exists():
            raise HTTPException(status_code=404, detail=f"未找到日期为 {pool_date} 的历史股票池")
        target_pool = history_path

    df = evaluate_auction_pool(pool_path=target_pool)
    if df.empty:
        return {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_evaluated": 0,
            "strong_signal_count": 0,
            "strong_signals": [],
            "all_rankings": [],
            "message": "未生成有效竞价评估（可能池子为空或尚未到开盘时间）"
        }

    records = df.to_dict(orient="records")
    strong = [r for r in records if r.get("竞价得分", 0) >= 75]

    return {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_evaluated": len(records),
        "strong_signal_count": len(strong),
        "strong_signals": strong,
        "all_rankings": records
    }

@app.get("/api/pool/latest", summary="获取最新 T-1 候选股票池")
def get_latest_pool():
    latest_path = project_root / "src" / "watch_pool_latest.csv"
    if not latest_path.exists():
        raise HTTPException(status_code=404, detail="最新股票池文件尚未生成，请先触发 /api/screen")
    
    df = pd.read_csv(latest_path)
    # 将 NaN 转为 None 保证 JSON 规范
    df = df.where(pd.notnull(df), None)
    return {
        "count": len(df),
        "updated_at": datetime.fromtimestamp(latest_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "stocks": df.to_dict(orient="records")
    }

@app.get("/api/pool/history", summary="列出所有按日期归档的历史股票池")
def list_history_pools():
    pool_dir = project_root / "src" / "data" / "pool"
    if not pool_dir.exists():
        return {"dates": []}
    
    files = sorted(pool_dir.glob("watch_pool_*.csv"))
    dates = [f.stem.replace("watch_pool_", "") for f in files]
    return {
        "count": len(dates),
        "available_dates": dates
    }

@app.get("/api/pool/history/{pool_date}", summary="获取指定日期的历史股票池")
def get_history_pool(pool_date: str):
    file_path = project_root / "src" / "data" / "pool" / f"watch_pool_{pool_date}.csv"
    if not file_path.exists():
        raise HTTPException(status_code=404, detail=f"未找到日期 {pool_date} 的股票池")
    
    df = pd.read_csv(file_path)
    df = df.where(pd.notnull(df), None)
    return {
        "date": pool_date,
        "count": len(df),
        "stocks": df.to_dict(orient="records")
    }

def _background_screen_task():
    global _screener_state
    try:
        run_screener_core()
        _screener_state["last_status"] = "success"
        _screener_state["message"] = "选股与池子构建成功完成"
    except Exception as e:
        _screener_state["last_status"] = "error"
        _screener_state["message"] = f"选股执行异常: {e}"
    finally:
        _screener_state["is_running"] = False

@app.post("/api/screen", summary="触发盘后选股任务 (异步后台)")
def trigger_screening(background_tasks: BackgroundTasks):
    global _screener_state
    if _screener_state["is_running"]:
        return {
            "status": "already_running",
            "message": "当前已有选股任务正在运行中，请勿重复触发"
        }
    
    _screener_state["is_running"] = True
    _screener_state["last_run_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _screener_state["last_status"] = "running"
    _screener_state["message"] = "盘后选股任务已在后台启动"

    background_tasks.add_task(_background_screen_task)

    return {
        "status": "started",
        "message": "任务已成功提交至后台处理，可通过 GET /api/screen/status 查看进度",
        "start_time": _screener_state["last_run_time"]
    }

@app.get("/api/screen/status", summary="查询选股任务运行状态")
def get_screen_status():
    return _screener_state

@app.get("/api/stock/{code}", summary="实时分析单只股票订单流与筹码密集峰 (POC)")
def analyze_single_stock(code: str):
    """
    输入 6 位股票代码（如 300308 或 600519），实时拉取最新分笔明细并计算：
    - VBP (Volume by Price) 筹码密集区与 POC 上沿
    - 突破状态 (is_breakout)
    - 主动买入比 (aggression_ratio)
    - 机构大单扫货次数与金额 (sweep_count, sweep_amount_wan)
    - 价格敏感度与同秒多笔拆单检测
    """
    analyzer = StockAdvancedAnalyzer(code)
    if not analyzer.fetch_data():
        raise HTTPException(status_code=400, detail=f"获取股票 {code} 分笔数据失败，请确认代码有效性")
    
    report = analyzer.compute_score()
    return {
        "code": code,
        "score": report.score,
        "details": report.details
    }

# ---------- 启动脚本入口 ----------
if __name__ == "__main__":
    import uvicorn
    # 默认启动在 127.0.0.1:8000
    uvicorn.run("api_server:app", host="0.0.0.0", port=8000, reload=False)
