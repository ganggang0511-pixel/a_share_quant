# -*- coding: utf-8 -*-
"""
全新中小盘选股并一键同步甲骨文云脚本
"""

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
print("=== [2/2] 正在将最新中小盘观察池同步至甲骨文云 ===")
print("=====================================================")
csv_path = project_root / "src" / "watch_pool_latest.csv"
key_path = Path.home() / ".ssh" / "ssh-key-2026-08-12.key"

if csv_path.exists() and key_path.exists():
    cmd = [
        "scp", "-P", "8687",
        "-o", "StrictHostKeyChecking=no",
        "-i", str(key_path),
        str(csv_path),
        "root@141.147.169.115:~/a_share_quant/src/watch_pool_latest.csv"
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0:
        print("[√] 同步成功！甲骨文云已更新为最新中小盘高弹性观察池。")
    else:
        print(f"[X] 上传失败: {res.stderr}")
else:
    print(f"[X] 未找到观察池文件或私钥: csv={csv_path.exists()}, key={key_path.exists()}")
