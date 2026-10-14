import sys
from pathlib import Path

# Add project root to sys.path so src package can be imported reliably
project_root = Path(__file__).resolve().parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

# Now we can import the modules using their package name "src"
def run_screener(date_arg=None):
    from src.watch_pool_builder import main as screener_main
    screener_main(date_arg)

def run_sniper():
    from src.auction_sniper import main as sniper_main
    sniper_main()

def run_tracker(trade_date=None):
    from src.paper_tracker import evaluate_day_settlement
    evaluate_day_settlement(trade_date)

if __name__ == "__main__":
    # Simple CLI: "python run_all.py screener [YYYYMMDD]" or "python run_all.py sniper" or "python run_all.py tracker [YYYYMMDD]"
    if len(sys.argv) > 1:
        cmd = sys.argv[1].lower()
        if cmd == "screener":
            date_arg = sys.argv[2].strip() if len(sys.argv) > 2 else None
            run_screener(date_arg)
        elif cmd == "sniper":
            run_sniper()
        elif cmd == "tracker":
            date_arg = sys.argv[2].strip() if len(sys.argv) > 2 else None
            run_tracker(date_arg)
        else:
            print(f"[错误] 未知子命令 '{sys.argv[1]}'. 可用命令: 'screener', 'sniper', 或 'tracker [YYYYMMDD]'.")
            sys.exit(1)
    else:
        print("用法: python run_all.py <screener|sniper|tracker> [args]")
        print("  screener : 盘后 15:40 选股与池子构建")
        print("  sniper   : 早盘 09:25 集合竞价决断排名")
        print("  tracker  : 盘后 16:00 T+1 纸面交易结算 (可选指定 T 日日期: tracker YYYYMMDD)")

