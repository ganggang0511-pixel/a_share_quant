#!/bin/bash
# ==============================================================================
# 甲骨文云 (Oracle Cloud) Linux 一键配置与定时任务安装脚本
# ==============================================================================

set -e

echo "=== [1/4] 校准系统时区为 Asia/Shanghai (北京时间) ==="
sudo timedatectl set-timezone Asia/Shanghai
echo "当前系统时间: $(date)"

echo "=== [2/4] 放行 Linux 本地防火墙 8000 端口 (甲骨文云实例常用) ==="
if command -v iptables &> /dev/null; then
    sudo iptables -I INPUT -p tcp --dport 8000 -j ACCEPT || true
fi
if command -v ufw &> /dev/null; then
    sudo ufw allow 8000/tcp || true
fi

echo "=== [3/4] 安装 Python 环境与依赖 ==="
sudo apt-get update -y
sudo apt-get install -y python3 python3-pip python3-venv cron curl

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [ ! -d ".venv" ]; then
    python3 -m venv .venv
fi
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo "=== [4/4] 注册 Linux Crontab 定时任务 (周一至周五 自动执行) ==="
# 清理可能存在的旧任务
crontab -l 2>/dev/null | grep -v "a_share_quant" > /tmp/cron_backup || true

# 添加量化选股与竞价定时任务
PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python"
cat << EOF >> /tmp/cron_backup
# A股量化系统：盘后选股与池子构建 (周一至周五 15:40)
40 15 * * 1-5 cd $SCRIPT_DIR && $PYTHON_BIN run_all.py screener >> $SCRIPT_DIR/screener_cron.log 2>&1 # a_share_quant
# A股量化系统：09:25集合竞价狙击决断 (周一至周五 09:25)
25 09 * * 1-5 cd $SCRIPT_DIR && $PYTHON_BIN run_all.py sniper >> $SCRIPT_DIR/sniper_cron.log 2>&1 # a_share_quant
EOF

crontab /tmp/cron_backup
rm -f /tmp/cron_backup

echo "================================================="
echo "[√] 甲骨文云部署就绪！"
echo "当前 Crontab 计划任务列表:"
crontab -l | grep "a_share_quant"
echo "如需启动 FastAPI 微服务，执行: "
echo "  source .venv/bin/activate && nohup python api_server.py > api_server.log 2>&1 &"
echo "================================================="
