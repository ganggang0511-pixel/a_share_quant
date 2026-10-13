import sys
sys.path.append('src')
from src.watch_pool_builder import _fetch_spot

def main():
    try:
        df = _fetch_spot(5)
        print(df.head())
    except Exception as e:
        print('Error during fetch_spot:', e)

if __name__ == '__main__':
    main()
