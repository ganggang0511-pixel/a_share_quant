# -*- coding: utf-8 -*-
"""
全新中小盘选股并一键同步云端脚本
"""

import os
import sys
import subprocess
from pathlib import Path

project_root = Path(__file__).resolve().parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from src.watch_pool_builder import main as run_screener

print("=====================================================")
print("=== [1/2] 正在执行全新【中小盘高弹性题材】选股流程 ===")
print("=====================================================")
run_screener()

print("\n=====================================================")
print("=== [2/2] 正在将最新中小盘观察池同步至云端服务器 ===")
print("=====================================================")
csv_path = project_root / "src" / "watch_pool_latest.csv"

# 从环境变量或 .env 读取
oracle_host = os.environ.get("ORACLE_HOST", "141.147.169.115")
oracle_port = os.environ.get("ORACLE_PORT", "8687")
oracle_user = os.environ.get("ORACLE_USER", "root")
oracle_key_env = os.environ.get("ORACLE_KEY_PATH", "")
if oracle_key_env:
    key_path = Path(os.path.expanduser(oracle_key_env))
else:
    key_path = Path.home() / ".ssh" / "ssh-key-2026-08-12.key"

if csv_path.exists() and key_path.exists() and oracle_host:
    cmd = [
        "scp", "-P", oracle_port,
        "-o", "StrictHostKeyChecking=accept-new",
        "-i", str(key_path),
        str(csv_path),
        f"{oracle_user}@{oracle_host}:~/a_share_quant/src/watch_pool_latest.csv"
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0:
        print(f"[√] 同步成功！云端 ({oracle_host}) 已更新为最新观察池。")
    else:
        print(f"[X] 上传失败: {res.stderr}")
else:
    print(f"[!] 跳过远程同步: csv_exists={csv_path.exists()}, key_exists={key_path.exists()}, host={oracle_host}")
