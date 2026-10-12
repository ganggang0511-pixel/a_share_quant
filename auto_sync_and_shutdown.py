# -*- coding: utf-8 -*-
"""
选股完成自动同步至甲骨文云并关机守护脚本
逻辑：
1. 监控本地 watch_pool_latest.csv 的生成（当前后台正在跑的选股任务）；
2. 生成后，自动将最新股票池 scp 同步上传至甲骨文云 (141.147.169.115)，确保周一 09:25 竞价狙击器有数据；
3. 执行安全关机倒计时 (60 秒)。
"""

import os
import sys
import time
import subprocess
from pathlib import Path

project_root = Path(__file__).resolve().parent
csv_path = project_root / "src" / "watch_pool_latest.csv"
key_path = Path.home() / ".ssh" / "ssh-key-2026-08-12.key"

print("=====================================================")
print("[关机守护者] 正在监控本地选股任务完成状态...")
print(f"目标文件: {csv_path}")
print("=====================================================")

# 轮询等待文件生成
while True:
    if csv_path.exists() and csv_path.stat().st_size > 100:
        break
    time.sleep(5)

print("\n[√] 选股任务全部完成！最新观察池已落地。")

# 1. 自动同步到甲骨文云
if key_path.exists():
    print("[1/2] 正在自动同步 watch_pool_latest.csv 到甲骨文云 (141.147.169.115)...")
    try:
        scp_cmd = [
            "scp", "-P", "8687",
            "-o", "StrictHostKeyChecking=no",
            "-i", str(key_path),
            str(csv_path),
            "root@141.147.169.115:~/a_share_quant/src/watch_pool_latest.csv"
        ]
        result = subprocess.run(scp_cmd, timeout=30, capture_output=True, text=True)
        if result.returncode == 0:
            print("[√] 甲骨文云数据同步成功！周一 09:25 云端服务可直接无缝决断。")
        else:
            print(f"[!] SCP 传输返回非 0 状态: {result.stderr}")
    except Exception as e:
        print(f"[!] 同步异常: {e}")
else:
    print("[!] 未找到默认私钥，跳过远程同步。")

# 2. 计划关机 (延迟 60 秒，留出用户缓冲时间)
print("\n[2/2] 正在计划关闭计算机 (60秒倒计时)...")
print("提示：若需取消关机，可在系统命令行输入: shutdown /a")
os.system("shutdown /s /t 60")
