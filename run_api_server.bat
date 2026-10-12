@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ========================================================
echo [A股量化狙击系统] FastAPI / Agent 微服务启动中...
echo 访问接口文档 (Swagger UI): http://127.0.0.1:8000/docs
echo 访问备用文档 (ReDoc):      http://127.0.0.1:8000/redoc
echo OpenAPI 规范地址:         http://127.0.0.1:8000/openapi.json
echo ========================================================
python api_server.py
pause
