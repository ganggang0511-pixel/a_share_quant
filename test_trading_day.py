import sys, os
sys.path.append(os.path.abspath('src'))
from utils.trading_calendar import is_trading_day
print('20261012', is_trading_day('20261012'))
print('20261013', is_trading_day('20261013'))
print('20261014', is_trading_day('20261014'))
