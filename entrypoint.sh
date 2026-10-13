#!/bin/bash
set -e
# 交易日校验\n# 如果今天不是交易日，则直接退出容器入口，避免无意义的任务执行\n today=$(date +%Y%m%d)\n if ! python - <<EOF\nimport sys\nfrom utils.trading_calendar import is_trading_day\nsys.exit(0) if is_trading_day('$today') else sys.exit(1)\nEOF\n then\n    echo "[✗] 非交易日 $today，容器入口提前退出"\n    exit 0\n fi
# 确保数据和日志目录存在
mkdir -p /app/src/data/pool /app/src/data/trade /app/logs

# 生成 cron 环境变量文件
cat <<EOF > /app/cron_env.sh
export API_HOST=${API_HOST:-127.0.0.1}
export API_PORT=${API_PORT:-8000}
export API_SECRET_KEY=${API_SECRET_KEY}
export AUCTION_AMOUNT_RATIO_THRESHOLD=${AUCTION_AMOUNT_RATIO_THRESHOLD:-0.01}
export COMMISSION_BPS=${COMMISSION_BPS:-2.5}
export STAMP_TAX_BPS=${STAMP_TAX_BPS:-5.0}
export SLIPPAGE_BPS=${SLIPPAGE_BPS:-15.0}
EOF
chmod +x /app/cron_env.sh
CRON_FILE="/etc/cron.d/quant_cron"
cat << EOF > "$CRON_FILE"
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin
TZ=Asia/Shanghai
# 15:40 选股
40 15 * * 1-5 root source /app/cron_env.sh && cd /app && python run_all.py screener >> /app/logs/screener_cron.log 2>&1
# 09:24:20 预热竞价狙击
24 09 * * 1-5 root source /app/cron_env.sh && sleep 20 && cd /app && python run_all.py sniper >> /app/logs/sniper_cron.log 2>&1
EOF

chmod 0644 "$CRON_FILE"
crontab "$CRON_FILE"

# 启动 cron 守护进程
service cron start || cron

echo "[√] Docker 内部 Crontab 定时任务已启动 (15:40 选股 & 09:24:20 竞价狙击)"

# 启动 FastAPI 微服务
exec uvicorn api_server:app --host 0.0.0.0 --port 8000
