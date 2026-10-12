# Dockerfile for A-Share Quant Engine
FROM python:3.11-slim

# 设置时区为亚洲/上海 (极为关键：确保 09:25 和 15:40 精确对齐A股交易时间)
ENV TZ=Asia/Shanghai
RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

WORKDIR /app

# 安装基础依赖与 cron 服务
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    cron \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 复制依赖并安装
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 复制代码与启动脚本
COPY . .
RUN chmod +x entrypoint.sh

# 暴露 FastAPI 微服务端口
EXPOSE 8000

# 入口点：同时启动后台 cron 任务调度与前台 uvicorn API 服务
ENTRYPOINT ["/app/entrypoint.sh"]
