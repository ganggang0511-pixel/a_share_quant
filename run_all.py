import sys
from pathlib import Path

# Add project root to sys.path so src package can be imported reliably
project_root = Path(__file__).resolve().parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))


def run_screener(date_arg=None):
    from src.watch_pool_builder import main as screener_main
    screener_main(date_arg)


def run_sniper():
    from src.auction_sniper import main as sniper_main
    sniper_main()


def run_tracker(trade_date=None):
    from src.paper_tracker import evaluate_day_settlement
    evaluate_day_settlement(trade_date)
    run_report(raise_errors=False)  # 结算后自动刷新看板；看板失败不影响结算


def run_report(raise_errors=True):
    try:
        from src.dashboard import build_dashboard
        print(f"[看板] 已生成: {build_dashboard()}")
    except Exception as e:
        if raise_errors:
            raise
        print(f"[看板] 生成失败（不影响结算）: {e}")


def run_archive(arg=None):
    from src.raw_archive import main as archive_main
    archive_main(arg)


USAGE = """用法: python run_all.py <command> [args]
  screener [YYYYMMDD]           : 盘后 15:40 选股与池子构建
  sniper                        : 早盘 09:25 集合竞价决断排名（同时存档竞价快照原文）
  tracker  [YYYYMMDD]           : 盘后 16:00 T+1 纸面交易结算（可指定 T 日），结算后自动刷新看板
  archive  [YYYYMMDD|backfill]  : 盘后 16:20 存档当日分钟线；backfill 补存最近 7 个交易日
  report                        : 重新生成跟踪看板 src/data/report/dashboard.html"""

if __name__ == "__main__":
    if len(sys.argv) > 1:
        cmd = sys.argv[1].lower()
        arg = sys.argv[2].strip() if len(sys.argv) > 2 else None
        if cmd == "screener":
            run_screener(arg)
        elif cmd == "sniper":
            run_sniper()
        elif cmd == "tracker":
            run_tracker(arg)
        elif cmd == "archive":
            run_archive(arg)
        elif cmd == "report":
            run_report()
        else:
            print(f"[错误] 未知子命令 '{sys.argv[1]}'.")
            print(USAGE)
            sys.exit(1)
    else:
        print(USAGE)
