# Dockerfile for A-Share Quant Engine
FROM python:3.11-slim

ENV TZ=Asia/Shanghai
WORKDIR /app

# 安装基础依赖、cron 与 tzdata 时区包
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    cron \
    curl \
    tzdata \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# 复制依赖并安装
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 复制代码与启动脚本，过滤 CRLF 换行符
COPY . .
RUN sed -i 's/\r$//' entrypoint.sh && chmod +x entrypoint.sh

# 暴露 FastAPI 微服务端口
EXPOSE 8000

# 入口点：同时启动后台 cron 任务调度与前台 uvicorn API 服务
ENTRYPOINT ["/app/entrypoint.sh"]
