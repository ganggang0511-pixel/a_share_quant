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

if __name__ == "__main__":
    # Simple CLI: "python run_all.py screener" or "python run_all.py sniper" or no args to run both sequentially
    if len(sys.argv) > 1:
        if sys.argv[1] == "screener":
            run_screener()
        elif sys.argv[1] == "sniper":
            run_sniper()
        else:
            print(f"Unknown command {sys.argv[1]}. Use 'screener' or 'sniper'.")
    else:
        run_screener()
        run_sniper()
