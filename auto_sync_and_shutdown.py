# -*- coding: utf-8 -*-
"""
选股完成自动同步至云服务器守护脚本
使用方式：
    python auto_sync_and_shutdown.py              # 仅监控并同步到云端
    python auto_sync_and_shutdown.py --shutdown   # 同步完成后安全关闭计算机
"""

import os
import sys
import time
import argparse
import subprocess
from pathlib import Path

# 尝试加载本地 .env 文件
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

project_root = Path(__file__).resolve().parent
csv_path = project_root / "src" / "watch_pool_latest.csv"

# 从环境变量或 .env 读取配置（避免硬编码 IP 与私钥）
oracle_host = os.environ.get("ORACLE_HOST", "").strip()
oracle_port = os.environ.get("ORACLE_PORT", "22").strip()
oracle_user = os.environ.get("ORACLE_USER", "ubuntu").strip()
oracle_key_env = os.environ.get("ORACLE_KEY_PATH", "").strip()
key_path = Path(os.path.expanduser(oracle_key_env)) if oracle_key_env else Path("")


parser = argparse.ArgumentParser(description="选股落地监控与云端同步脚本")
parser.add_argument("--shutdown", action="store_true", help="选股并同步完成后是否关闭本机计算机 (默认不关机)")
parser.add_argument("--timeout", type=int, default=1800, help="最长等待超时时间(秒)，默认 1800 秒 (30分钟)")
args = parser.parse_args()

print("=====================================================")
print(f"[数据同步守护] 监控本地选股任务完成状态 (超时限制: {args.timeout}秒)...")
print(f"目标文件: {csv_path}")
print("=====================================================")

start_t = time.time()
synced = False

# 轮询等待新文件生成（必须是在本次守护启动之后生成/更新的文件，防止误判昨日历史旧文件）
while time.time() - start_t < args.timeout:
    if csv_path.exists() and csv_path.stat().st_size > 100:
        if csv_path.stat().st_mtime >= start_t:
            synced = True
            break
    time.sleep(5)

if not synced:
    print(f"\n[X] 等待超时 ({args.timeout}秒)，未检测到新版观察池生成，退出守护程序。")
    sys.exit(1)

print("\n[√] 选股任务已就绪！新版观察池已成功落地。")

upload_success = True
# 1. 自动同步到云端
if key_path.exists() and oracle_host:
    print(f"[1/2] 正在自动同步 watch_pool_latest.csv 到云服务器 ({oracle_host})...")
    try:
        scp_cmd = [
            "scp", "-P", oracle_port,
            "-o", "StrictHostKeyChecking=accept-new",
            "-i", str(key_path),
            str(csv_path),
            f"{oracle_user}@{oracle_host}:~/a_share_quant/src/watch_pool_latest.csv"
        ]
        result = subprocess.run(scp_cmd, timeout=30, capture_output=True, text=True)
        if result.returncode == 0:
            print("[√] 云端数据同步成功！次日 09:25 云端服务可直接无缝决断。")
        else:
            upload_success = False
            print(f"[!] SCP 传输返回非 0 状态: {result.stderr.strip()}")
    except Exception as e:
        upload_success = False
        print(f"[!] 同步异常: {e}")
else:
    print("[!] 未找到有效私钥或未配置云端地址，跳过远程同步。")

# 2. 只有在明确传入 --shutdown 且无传输失败时才触发关机
if args.shutdown:
    if not upload_success:
        print("\n[警告] 云端同步发生错误，为便于排查问题，取消自动关机计划！")
    else:
        print("\n[2/2] 已显式指定 --shutdown 且数据同步成功，计划关闭计算机 (60秒倒计时)...")
        print("提示：若需取消关机，可在系统命令行输入: shutdown /a")
        if sys.platform == "win32":
            os.system("shutdown /s /t 60")
        else:
            os.system("shutdown -h +1")
else:
    print("\n[2/2] 默认模式：保持系统开机运行。")
