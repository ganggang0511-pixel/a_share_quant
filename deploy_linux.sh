#!/bin/bash
# ==============================================================================
# 甲骨文云 (Oracle Cloud) Linux 一键配置与定时任务安装脚本
# ==============================================================================

set -e

echo "=== [1/4] 校准系统时区为 Asia/Shanghai (北京时间) ==="
sudo timedatectl set-timezone Asia/Shanghai
echo "当前系统时间: $(date)"

echo "=== [2/4] 端口安全 ==="
# API / 网页面板只监听 127.0.0.1:8000，不对公网开放（面板能执行任务）。
# 访问方式：在自己电脑执行 ssh -L 8000:127.0.0.1:8000 用户名@服务器，再打开 http://127.0.0.1:8000/panel
# 旧版本脚本曾执行 iptables/ufw 放行 8000，这里顺手撤掉（不存在时忽略）
if command -v ufw &> /dev/null; then
    sudo ufw delete allow 8000/tcp 2>/dev/null || true
fi
if command -v iptables &> /dev/null; then
    while sudo iptables -D INPUT -p tcp --dport 8000 -j ACCEPT 2>/dev/null; do :; done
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
# 安全临时文件，避免固定 /tmp 路径 symlink 抢占
CRON_TMP=$(mktemp /tmp/asq_cron.XXXXXX)
trap 'rm -f "$CRON_TMP"' EXIT

# 清理可能存在的旧任务
crontab -l 2>/dev/null | grep -v "a_share_quant" > "$CRON_TMP" || true

# 添加量化选股与竞价定时任务
PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python"
cat << EOF >> "$CRON_TMP"
# A股量化系统：盘后选股与池子构建 (周一至周五 15:40)
40 15 * * 1-5 cd $SCRIPT_DIR && $PYTHON_BIN run_all.py screener >> $SCRIPT_DIR/screener_cron.log 2>&1 # a_share_quant
# A股量化系统：09:25集合竞价狙击决断 (周一至周五 09:24:20 预热唤醒，等待09:25撮合切片广播)
24 09 * * 1-5 sleep 20 && cd $SCRIPT_DIR && $PYTHON_BIN run_all.py sniper >> $SCRIPT_DIR/sniper_cron.log 2>&1 # a_share_quant
# A股量化系统：T+1 纸面交易结算 + 刷新看板 (周一至周五 16:00)
00 16 * * 1-5 cd $SCRIPT_DIR && $PYTHON_BIN run_all.py tracker >> $SCRIPT_DIR/tracker_cron.log 2>&1 # a_share_quant
# A股量化系统：原始分钟线存档 (周一至周五 16:20)
20 16 * * 1-5 cd $SCRIPT_DIR && $PYTHON_BIN run_all.py archive >> $SCRIPT_DIR/archive_cron.log 2>&1 # a_share_quant
EOF

crontab "$CRON_TMP"

echo "================================================="
echo "[√] 甲骨文云部署就绪！"
echo "当前 Crontab 计划任务列表:"
crontab -l | grep "a_share_quant"
echo "================================================="

echo "=== [5/5] 注册 API / 网页面板常驻服务 (systemd: asq-api) ==="
if [ ! -f "$SCRIPT_DIR/.env" ]; then
    cp "$SCRIPT_DIR/.env.example" "$SCRIPT_DIR/.env"
fi
if ! grep -qE '^API_SECRET_KEY=[^[:space:]#]+' "$SCRIPT_DIR/.env"; then
    NEW_KEY=$(python3 -c "import secrets;print(secrets.token_urlsafe(24))")
    sed -i '/^API_SECRET_KEY=/d' "$SCRIPT_DIR/.env"
    echo "API_SECRET_KEY=$NEW_KEY" >> "$SCRIPT_DIR/.env"
    echo "[!] 已自动生成 API_SECRET_KEY（写入 .env）：$NEW_KEY"
fi
if command -v systemctl &> /dev/null; then
    sudo tee /etc/systemd/system/asq-api.service > /dev/null <<EOF
[Unit]
Description=A-Share Quant API + Web Panel
After=network-online.target

[Service]
User=$(id -un)
WorkingDirectory=$SCRIPT_DIR
Environment=TZ=Asia/Shanghai
Environment=API_HOST=127.0.0.1
ExecStart=$PYTHON_BIN $SCRIPT_DIR/api_server.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
    sudo systemctl daemon-reload
    sudo systemctl enable asq-api
    sudo systemctl restart asq-api
    echo "[√] asq-api 已启动并设为开机自启：http://127.0.0.1:8000/panel"
else
    echo "未检测到 systemd，请手动启动：source .venv/bin/activate && nohup python api_server.py > api_server.log 2>&1 &"
fi
echo "访问面板：在自己电脑执行 ssh -L 8000:127.0.0.1:8000 用户名@服务器，然后打开 http://127.0.0.1:8000/panel"
echo "API Key 查看：grep API_SECRET_KEY $SCRIPT_DIR/.env"
