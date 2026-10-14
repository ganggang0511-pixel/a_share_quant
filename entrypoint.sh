#!/bin/bash
set -e

# 确保数据和日志目录存在
mkdir -p /app/src/data/pool /app/src/data/trade /app/logs

# 生成 cron 环境变量文件 (变量加引号防特殊字符解析错误)
cat <<EOF > /app/cron_env.sh
export API_HOST="${API_HOST:-127.0.0.1}"
export API_PORT="${API_PORT:-8000}"
export API_SECRET_KEY="${API_SECRET_KEY}"
export AUCTION_AMOUNT_RATIO_THRESHOLD="${AUCTION_AMOUNT_RATIO_THRESHOLD:-0.01}"
export COMMISSION_BPS="${COMMISSION_BPS:-2.5}"
export STAMP_TAX_BPS="${STAMP_TAX_BPS:-5.0}"
export SLIPPAGE_BPS="${SLIPPAGE_BPS:-15.0}"
EOF
chmod +x /app/cron_env.sh

CRON_FILE="/etc/cron.d/quant_cron"
cat << EOF > "$CRON_FILE"
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin
TZ=Asia/Shanghai
# 09:24:20 预热竞价狙击 (使用 POSIX 点号替代 source 兼容 dash)
24 09 * * 1-5 root . /app/cron_env.sh && sleep 20 && cd /app && python run_all.py sniper >> /app/logs/sniper_cron.log 2>&1
# 15:40 选股
40 15 * * 1-5 root . /app/cron_env.sh && cd /app && python run_all.py screener >> /app/logs/screener_cron.log 2>&1
# 16:00 T+1 纸面交易结算
00 16 * * 1-5 root . /app/cron_env.sh && cd /app && python run_all.py tracker >> /app/logs/tracker_cron.log 2>&1
# 16:20 原始分钟线存档（新浪只保留约 8 个交易日，必须每天存）
20 16 * * 1-5 root . /app/cron_env.sh && cd /app && python run_all.py archive >> /app/logs/archive_cron.log 2>&1
EOF

chmod 0644 "$CRON_FILE"

# 启动 cron 守护进程 (/etc/cron.d/ 由 cron 守护进程自动扫描加载，无需重复 crontab "$CRON_FILE")
service cron start || cron

echo "[√] Docker 内部 Crontab 定时任务已启动 (09:24 竞价狙击 & 15:40 选股 & 16:00 T+1结算)"

if [ -z "${API_SECRET_KEY}" ]; then echo "[!] 未设置 API_SECRET_KEY：网页面板 /panel 的执行接口会被禁用，请在 .env 中设置"; fi

# 启动 FastAPI 微服务（含网页面板 /panel） (支持通过环境变量动态配置端口)
APP_PORT="${API_PORT:-8000}"
exec uvicorn api_server:app --host 0.0.0.0 --port "$APP_PORT"
