# Dockerfile for A-Share Quant Engine
FROM python:3.11-slim

# 设置时区为亚洲/上海 (极为关键：确保 09:25 和 15:40 时间精确匹配A股交易时间)
ENV TZ=Asia/Shanghai
RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

WORKDIR /app

# 安装基础依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    cron \
    curl \
    && rm -rf /var/lib/apt/lists/*

# 复制依赖文件并安装
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 复制代码
COPY . .

# 暴露 FastAPI 微服务端口
EXPOSE 8000

# 默认启动 FastAPI 微服务
CMD ["uvicorn", "api_server:app", "--host", "0.0.0.0", "--port", "8000"]
