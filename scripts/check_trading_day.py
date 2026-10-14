import sys
from pathlib import Path

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from utils.trading_calendar import is_trading_day

def main():
    print('20261012', is_trading_day('20261012'))
    print('20261013', is_trading_day('20261013'))
    print('20261014', is_trading_day('20261014'))

if __name__ == '__main__':
    main()
