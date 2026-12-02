# -*- coding: utf-8 -*-
"""
A股量化微观订单流 & 竞价狙击微服务 (FastAPI / Agent Tool Server)
可供 OpenClaw、AgentScope、Dify、Coze 或自定义 Python 脚本作为 Tool / Action 远程调用。
"""

import os
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any

from fastapi import FastAPI, BackgroundTasks, HTTPException, Query, Security, Depends
from fastapi.security import APIKeyHeader, HTTPBearer, HTTPAuthorizationCredentials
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
from src.paper_tracker import evaluate_day_settlement

# 安全密钥配置 (从环境变量或 .env 读取；必须先 load_dotenv 再读取，否则非 Docker 部署时 .env 里的密钥不生效)
try:
    from dotenv import load_dotenv
    load_dotenv(project_root / ".env")
except ImportError:
    pass
API_SECRET_KEY = os.environ.get("API_SECRET_KEY", "").strip()

app = FastAPI(
    title="A-Share Quant Engine Microservice",
    description="A股盘后微观订单流选股、POC密集峰识别、09:25集合竞价狙击与真实成本向前纸面交易跟踪微服务",
    version="1.1.0",
    docs_url=None,  # 禁用默认 Swagger UI，使用自定义文档页
)

# 允许跨域（注：当 allow_origins 为通配符 ["*"] 时，allow_credentials 必须为 False）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------- 请求限流中间件 (按 IP 滑动窗口，返回标准 429) ----------
import time
from fastapi import Request
from fastapi.responses import JSONResponse, HTMLResponse

RATE_LIMIT = int(os.environ.get("API_RATE_LIMIT_PER_MIN", 100))
_WINDOW_SECONDS = 60
_MAX_IP_AGE_SECONDS = 3600  # 只保留最近 1 小时内的 IP 记录，防止字典无限增长
_CLEANUP_INTERVAL_SECONDS = 300  # 每 5 分钟执行一次清理
_last_cleanup_time = time.time()
_ip_request_log: Dict[str, List[float]] = {}
_ip_log_lock = threading.Lock()

@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    # 放行文档及健康检查接口
    if request.url.path in ["/", "/docs", "/openapi.json", "/redoc", "/readyz", "/panel"] or request.url.path.startswith("/api/panel/"):
        return await call_next(request)

    client_ip = request.client.host if request.client else "unknown"
    now = time.time()

    global _last_cleanup_time
    with _ip_log_lock:
        # 定时清理超过 1 小时未活跃的 IP 记录，防止内存持续膨胀
        if now - _last_cleanup_time > _CLEANUP_INTERVAL_SECONDS:
            _last_cleanup_time = now
            stale_ips = [
                ip for ip, times in _ip_request_log.items()
                if not times or (now - times[-1] > _MAX_IP_AGE_SECONDS)
            ]
            for ip in stale_ips:
                del _ip_request_log[ip]

        timestamps = _ip_request_log.get(client_ip, [])
        timestamps = [t for t in timestamps if now - t < _WINDOW_SECONDS]
        if len(timestamps) >= RATE_LIMIT:
            # 严禁在 middleware 中 raise HTTPException (会被 Starlette 转为 500)，直接返回 429 JSONResponse
            return JSONResponse(
                status_code=429,
                content={"detail": "Too Many Requests: Rate limit exceeded. Try again later."}
            )
        timestamps.append(now)
        _ip_request_log[client_ip] = timestamps

    return await call_next(request)


import secrets
import re
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
bearer_scheme = HTTPBearer(auto_error=False)

def verify_api_auth(
    api_key: Optional[str] = Security(api_key_header),
    bearer: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme)
):
    if not API_SECRET_KEY:
        # 开发/局域网模式下未配置密钥，直接放行
        return True

    token = api_key or (bearer.credentials if bearer else None)
    if not token or not secrets.compare_digest(token, API_SECRET_KEY):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: Invalid or missing API Key. Please provide via 'X-API-Key' header or 'Authorization: Bearer <token>'."
        )
    return True


# ---------- 状态跟踪 ----------
_screener_lock = threading.Lock()
_screener_state = {
    "is_running": False,
    "last_run_time": None,
    "last_status": "idle",
    "message": "服务就绪"
}

# ---------- 网页操作面板 (/panel) ----------
from fastapi import Response
from src.web_panel import build_panel_router

app.include_router(build_panel_router(project_root, verify_api_auth, lambda: bool(API_SECRET_KEY)))


@app.get("/readyz", include_in_schema=False)
def readyz():
    return Response(status_code=204)


@app.get("/docs", include_in_schema=False, response_class=HTMLResponse)
def custom_docs():
    docs_file = project_root / "src" / "api_docs.html"
    if not docs_file.exists():
        raise HTTPException(status_code=404, detail="API 文档页面不存在")
    return HTMLResponse(content=docs_file.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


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
        "version": "1.1.0",
        "auth_enabled": bool(API_SECRET_KEY),
        "current_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "endpoints": {
            "GET /api/snipe": "获取今日 09:25 集合竞价决断排名（得分>=75 为强买点）",
            "GET /api/pool/latest": "获取最新 T-1 候选股票池（POC上沿、主动买入比、大单扫货等）",
            "GET /api/pool/history": "获取已归档的历史股票池日期列表",
            "POST /api/screen": "触发盘后全市场选股与分笔订单流分析（异步后台执行，需鉴权）",
            "GET /api/screen/status": "查询盘后选股任务运行状态",
            "GET /api/stock/{code}": "实时分析单只股票的日内订单流与 POC 筹码密集峰",
            "GET /api/trade/ledger": "查看历史向前纸面交易结算账本（真实扣除手续费与滑点）",
        },
        "panel_url": "/panel",
        "docs_url": "/docs"
    }

def _load_saved_sniper_result():
    """读取 09:25 定时任务已存盘的竞价决断结果。

    只有当日的存盘结果才可用（报价时间前 8 位 == 今天），且其中须有有效行；
    文件缺失/损坏/非当日/全无效时返回 None，调用方继续用现抓结果。
    """
    latest = project_root / "src" / "data" / "trade" / "sniper_result_latest.csv"
    if not latest.exists():
        return None
    try:
        saved = pd.read_csv(latest, encoding="utf-8-sig")
    except Exception:
        return None
    if saved.empty or "数据有效" not in saved.columns or "报价时间" not in saved.columns:
        return None
    quote_date = str(saved.iloc[0]["报价时间"])[:8]
    if quote_date != datetime.now().strftime("%Y%m%d"):
        return None
    valid = saved["数据有效"].astype(str).str.lower().isin(["true", "1"])
    if not bool(valid.any()):
        return None
    # 与现抓结果对齐：代码统一为 6 位字符串（read_csv 会把纯数字代码读成 int）
    if "代码" in saved.columns:
        saved["代码"] = saved["代码"].astype(str).str.zfill(6)
    return saved


@app.get("/api/snipe", summary="09:25 集合竞价狙击决断 (Agent 核心工具)", dependencies=[Depends(verify_api_auth)])
def api_snipe(pool_date: Optional[str] = Query(None, description="指定历史池日期(如 20261012)，默认读取最新池")):
    """
    智能体（OpenClaw/AgentScope）可直接调用的集合竞价狙击工具：
    - 秒级抓取池内所有股票腾讯 09:25 开盘快照 (内置广播等待保护机制)
    - 验证三大决断：开在 POC 上沿、金额抢筹达标、良性高开区间
    - 评分 >= 75 即为确定性较强的竞价异动买点
    - 09:30 后现抓快照失效时，返回今早 09:25 定时任务已存盘的结果
     （响应带 source=saved_09:25_result 注明），而不是全 0 分的无效快照
    """
    target_pool = None
    if pool_date:
        if not re.match(r"^\d{8}$", pool_date):
            raise HTTPException(status_code=400, detail="pool_date 格式无效，必须为 8 位数字 (如 20261012)")
        history_path = project_root / "src" / "data" / "pool" / f"watch_pool_{pool_date}.csv"
        if not history_path.exists():
            raise HTTPException(status_code=404, detail=f"未找到日期为 {pool_date} 的历史股票池")
        target_pool = history_path

    df = evaluate_auction_pool(pool_path=target_pool)
    live_valid = (
        not df.empty
        and "数据有效" in df.columns
        and bool(df["数据有效"].astype(str).str.lower().isin(["true", "1"]).any())
    )
    if not live_valid and pool_date is None:
        # 09:30 后现抓快照已失效（或尚未到 09:25）：返回今早 09:25 定时任务
        # 已存盘的决断结果，而不是全 0 分的无效快照。
        saved = _load_saved_sniper_result()
        if saved is not None:
            records = saved.to_dict(orient="records")
            strong = [r for r in records if r.get("竞价得分", 0) >= 75]
            return {
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "total_evaluated": len(records),
                "strong_signal_count": len(strong),
                "strong_signals": strong,
                "all_rankings": records,
                "source": "saved_09:25_result",
                "message": "集合竞价窗口已过（09:30 后现抓快照失效），返回今早 09:25 定时任务已存盘的决断结果",
            }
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

@app.get("/api/pool/latest", summary="获取最新 T-1 候选股票池", dependencies=[Depends(verify_api_auth)])
def get_latest_pool():
    script_dir = project_root / "src"
    latest_path = script_dir / "watch_pool_latest.csv"

    # 优先查找最新的 watch_pool_*_exec_*.csv 或 watch_pool_latest.csv
    candidates = list(script_dir.glob("watch_pool_*_exec_*.csv"))
    if latest_path.exists():
        candidates.append(latest_path)
    if not candidates:
        archive_candidates = list((project_root / "src" / "data" / "pool").glob("watch_pool_*.csv"))
        candidates.extend(archive_candidates)

    if not candidates:
        raise HTTPException(status_code=404, detail="最新股票池文件尚未生成，请先触发 /api/screen")

    target_file = max(candidates, key=lambda f: f.stat().st_mtime)
    df = pd.read_csv(target_file)
    df = df.where(pd.notnull(df), None)
    return {
        "source_file": target_file.name,
        "count": len(df),
        "updated_at": datetime.fromtimestamp(target_file.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "stocks": df.to_dict(orient="records")
    }

@app.get("/api/pool/history", summary="列出所有按日期归档的历史股票池", dependencies=[Depends(verify_api_auth)])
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

@app.get("/api/pool/history/{pool_date}", summary="获取指定日期的历史股票池", dependencies=[Depends(verify_api_auth)])
def get_history_pool(pool_date: str):
    if not re.match(r"^\d{8}$", pool_date):
        raise HTTPException(status_code=400, detail="pool_date 格式无效，必须为 8 位数字 (如 20261012)")
    file_path = project_root / "src" / "data" / "pool" / f"watch_pool_{pool_date}.csv"
    if not file_path.exists():
        raise HTTPException(status_code=404, detail=f"未找到日期 {pool_date} 的股票池")
    
    df = pd.read_csv(file_path)
    df = df.where(df.notna(), None)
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

@app.post("/api/screen", summary="触发盘后选股任务 (异步后台，需鉴权)", dependencies=[Depends(verify_api_auth)])
def trigger_screening(background_tasks: BackgroundTasks):
    global _screener_state
    with _screener_lock:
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

@app.get("/api/screen/status", summary="查询选股任务运行状态", dependencies=[Depends(verify_api_auth)])
def get_screen_status():
    return _screener_state

@app.get("/api/stock/{code}", summary="实时分析单只股票订单流与筹码密集峰 (POC)", dependencies=[Depends(verify_api_auth)])
def analyze_single_stock(code: str, market_cap: Optional[float] = Query(None, description="流通市值(元)，用于自适应大单门槛")):
    """
    输入 6 位股票代码（如 300308 或 600519），实时拉取最新分笔明细并计算：
    - VBP 筹码密集区与 POC 上沿
    - 突破状态 (is_breakout) 与 POC 集中度
    - 主动买入比 (aggression_ratio) 与真实大单扫货金额及占比 (sweep_ratio)
    """
    analyzer = StockAdvancedAnalyzer(code, market_cap=market_cap or 0.0)
    if not analyzer.fetch_data():
        raise HTTPException(status_code=400, detail=f"获取股票 {code} 分笔数据失败，请确认代码有效性")
    
    now = datetime.now()
    is_trading = (9 <= now.hour < 15) and (now.weekday() < 5)
    report = analyzer.compute_score()
    return {
        "code": code,
        "market_cap": market_cap,
        "data_cutoff_time": now.strftime("%Y-%m-%d %H:%M:%S"),
        "data_scope": "盘中实时切片" if is_trading else "全天收盘切片",
        "score": report.score,
        "details": report.details
    }

@app.get("/api/trade/ledger", summary="查看向前纸面交易历史结算账本", dependencies=[Depends(verify_api_auth)])
def get_paper_trading_ledger():
    ledger_path = project_root / "src" / "data" / "trade" / "paper_trading_ledger.csv"
    if not ledger_path.exists():
        return {
            "count": 0,
            "message": "纸面交易账本尚无记录。盘后调用 python run_all.py tracker 可自动结算累积样本。"
        }
    df = pd.read_csv(ledger_path)
    df = df.where(pd.notnull(df), None)
    return {
        "count": len(df),
        "records": df.to_dict(orient="records")
    }


# ---------- 启动脚本入口 ----------
if __name__ == "__main__":
    import uvicorn
    # 默认绑定 127.0.0.1 保证安全性；可通过 API_HOST 环境变量指定 0.0.0.0
    host = os.environ.get("API_HOST", "127.0.0.1")
    port = int(os.environ.get("API_PORT", 8000))
    print(f"[*] 启动量化 API 微服务: http://{host}:{port} (鉴权模式: {'启用' if API_SECRET_KEY else '关闭/开发模式'})")
    uvicorn.run("api_server:app", host=host, port=port, reload=False)
