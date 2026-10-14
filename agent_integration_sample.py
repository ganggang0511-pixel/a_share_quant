# -*- coding: utf-8 -*-
"""
智能体集成示例：如何让 OpenClaw / AgentScope 调用本量化服务

支持两种方式：
方式 1：HTTP / OpenAPI 远程调用（推荐，支持 OpenClaw, Dify, 飞书机器人, LangChain）
方式 2：AgentScope ServiceToolkit 本地进程包装
"""

import os
import requests

API_BASE = os.environ.get("QUANT_API_BASE", "http://127.0.0.1:8000").rstrip("/")
API_SECRET_KEY = os.environ.get("API_SECRET_KEY", "").strip()

def _get_headers() -> dict:
    headers = {}
    if API_SECRET_KEY:
        headers["X-API-Key"] = API_SECRET_KEY
    return headers

# =====================================================================
# 示例 1: OpenClaw / 通用智能体 HTTP 工具调用
# =====================================================================

def tool_snipe_auction(pool_date: str = None) -> dict:
    """
    【智能体竞价决断工具】
    在 09:25:05 调用此工具获取今日开盘集合竞价决断排名与买点信号。
    """
    params = {}
    if pool_date:
        params["pool_date"] = pool_date
    resp = requests.get(f"{API_BASE}/api/snipe", params=params, headers=_get_headers(), timeout=10)
    resp.raise_for_status()
    return resp.json()

def tool_get_latest_watch_pool() -> dict:
    """
    【智能体选股池查询工具】
    获取前一交易日盘后清洗筛选出的前 25 只核心股票与 POC 筹码位置。
    """
    resp = requests.get(f"{API_BASE}/api/pool/latest", headers=_get_headers(), timeout=5)
    resp.raise_for_status()
    return resp.json()

def tool_analyze_stock(code: str) -> dict:
    """
    【智能体单票深度诊断工具】
    输入 6 位股票代码，获取日内订单流微观特征（POC筹码峰、主动买入比、大单扫货强度）。
    """
    resp = requests.get(f"{API_BASE}/api/stock/{code}", headers=_get_headers(), timeout=30)
    resp.raise_for_status()
    return resp.json()


# =====================================================================
# 示例 2: AgentScope 集成代码模版 (基于 agentscope.service)
# =====================================================================

def get_agentscope_service_toolkit():
    """
    如使用阿里 AgentScope，可将上述函数加入 ServiceToolkit：
    """
    try:
        from agentscope.service import ServiceToolkit, ServiceResponse, ServiceExecStatus

        toolkit = ServiceToolkit()

        def agentscope_snipe_tool(pool_date: str = None) -> ServiceResponse:
            """集合竞价决断工具，支持指定池日期"""
            try:
                res = tool_snipe_auction(pool_date=pool_date)
                return ServiceResponse(status=ServiceExecStatus.SUCCESS, content=res)
            except Exception as e:
                return ServiceResponse(status=ServiceExecStatus.ERROR, content=str(e))

        def agentscope_pool_tool() -> ServiceResponse:
            """最新选股池查询工具"""
            try:
                res = tool_get_latest_watch_pool()
                return ServiceResponse(status=ServiceExecStatus.SUCCESS, content=res)
            except Exception as e:
                return ServiceResponse(status=ServiceExecStatus.ERROR, content=str(e))

        toolkit.add(agentscope_snipe_tool)
        toolkit.add(agentscope_pool_tool)
        return toolkit
    except ImportError:
        return None


if __name__ == "__main__":
    print("=== 正在测试与 FastAPI 服务的连通性 ===")
    try:
        health = requests.get(API_BASE, headers=_get_headers(), timeout=3).json()
        print(f"[√] 服务正常在线: {health.get('service')} (版本: {health.get('version')}, 状态: {health.get('status')})")
        
        # 1. 查询最新池
        pool = tool_get_latest_watch_pool()
        print(f"[√] 成功获取观察池股票数量: {pool.get('count', 0)} 只")

        # 2. 查询竞价狙击决断
        snipe = tool_snipe_auction()
        print(f"[√] 竞价评估完成，评估标的: {snipe.get('total_evaluated')} 只，强信号标的: {snipe.get('strong_signal_count')} 只")
    except requests.exceptions.ConnectionError:
        print("[!] 尚未启动微服务，请先双击运行 'run_api_server.bat'")
    except Exception as e:
        print(f"[提示] 测试响应: {e}")
