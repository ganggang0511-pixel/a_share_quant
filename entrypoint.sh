#!/bin/bash
set -e

# 确保数据和日志目录存在
mkdir -p /app/src/data/pool /app/src/data/trade /app/logs

# 在容器内配置 crontab 调度
CRON_FILE="/etc/cron.d/quant_cron"
cat << EOF > "$CRON_FILE"
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin
TZ=Asia/Shanghai
# 15:40 选股
40 15 * * 1-5 root cd /app && python run_all.py screener >> /app/logs/screener_cron.log 2>&1
# 09:24:20 预热竞价狙击
24 09 * * 1-5 root sleep 20 && cd /app && python run_all.py sniper >> /app/logs/sniper_cron.log 2>&1
EOF

chmod 0644 "$CRON_FILE"
crontab "$CRON_FILE"

# 启动 cron 守护进程
service cron start || cron

echo "[√] Docker 内部 Crontab 定时任务已启动 (15:40 选股 & 09:24:20 竞价狙击)"

# 启动 FastAPI 微服务
exec uvicorn api_server:app --host 0.0.0.0 --port 8000
