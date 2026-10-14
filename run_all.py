import sys
from pathlib import Path

# Add project root to sys.path so src package can be imported reliably
project_root = Path(__file__).resolve().parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

# Now we can import the modules using their package name "src"
def run_screener():
    from src.watch_pool_builder import main as screener_main
    screener_main()

def run_sniper():
    from src.auction_sniper import main as sniper_main
    sniper_main()

def run_tracker(trade_date=None):
    from src.paper_tracker import evaluate_day_settlement
    evaluate_day_settlement(trade_date)

if __name__ == "__main__":
    # Simple CLI: "python run_all.py screener" or "python run_all.py sniper" or "python run_all.py tracker [YYYYMMDD]"
    if len(sys.argv) > 1:
        cmd = sys.argv[1].lower()
        if cmd == "screener":
            run_screener()
        elif cmd == "sniper":
            run_sniper()
        elif cmd == "tracker":
            date_arg = sys.argv[2].strip() if len(sys.argv) > 2 else None
            run_tracker(date_arg)
        else:
            print(f"Unknown command {sys.argv[1]}. Use 'screener', 'sniper', or 'tracker'.")
    else:
        run_screener()
        run_sniper()

