import sys
from pathlib import Path

# 将项目根目录置入 sys.path
project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from src.watch_pool_builder import _fetch_spot

def main():
    try:
        df = _fetch_spot(5)
        print("Fetched spot head:\n", df.head())
    except Exception as e:
        print('Error during fetch_spot:', e)
        sys.exit(1)

if __name__ == '__main__':
    main()
