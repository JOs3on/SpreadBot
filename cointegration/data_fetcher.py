import requests
import json
import pandas as pd
import time
import os
import argparse
from datetime import datetime, timedelta, timezone

# Public Hyperliquid API: candleSnapshot is capped at 5000 candles (~3.5 days of 1m data).
# Dwellir (api-hyperliquid-index.n.dwellir.com) does NOT support candleSnapshot — only meta.
HYPERLIQUID_API_URL = "https://api.hyperliquid.xyz/info"
ASTER_API_URL = "https://fapi.asterdex.com/fapi/v1/klines"
DYDX_API_URL = "https://indexer.dydx.trade/v4/candles/perpetualMarkets"

def fetch_hyperliquid(coin: str, start_time_ms: int, end_time_ms: int):
    headers = {"Content-Type": "application/json"}
    all_candles = []
    current_start = start_time_ms
    
    while current_start < end_time_ms:
        req_data = {
            "type": "candleSnapshot",
            "req": {
                "coin": coin, "interval": "1m",
                "startTime": current_start, "endTime": end_time_ms
            }
        }
        res = requests.post(HYPERLIQUID_API_URL, json=req_data, headers=headers)
        if res.status_code != 200:
            print(f"Hyperliquid {coin} error: {res.text}")
            break
        data = res.json()
        if not data or not isinstance(data, list):
            break
        all_candles.extend(data)
        last_t = data[-1]['t']
        # Only break if we got a partial page (fewer than max 5000 candles)
        if len(data) < 5000 and last_t <= current_start:
            break
        if last_t <= current_start:
            # Full page but no forward progress — prevent infinite loop
            break
        current_start = last_t + 60000
        time.sleep(0.2)
        
    df = pd.DataFrame(all_candles)
    if not df.empty:
        df['datetime'] = pd.to_datetime(df['t'], unit='ms')
        df.set_index('datetime', inplace=True)
        # return 'c' for close price
        df = df[['c']].rename(columns={'c': 'close'})
        df['close'] = df['close'].astype(float)
        return df
    return pd.DataFrame()

def fetch_aster(coin: str, start_time_ms: int, end_time_ms: int):
    all_candles = []
    current_start = start_time_ms
    
    while current_start < end_time_ms:
        params = {
            'symbol': coin, 'interval': '1m', 
            'startTime': current_start, 'endTime': end_time_ms, 'limit': 1500
        }
        res = requests.get(ASTER_API_URL, params=params)
        if res.status_code != 200:
            print(f"Aster {coin} error: {res.text}")
            break
        data = res.json()
        if not data or not isinstance(data, list):
            break
        all_candles.extend(data)
        last_t = data[-1][0]
        if last_t <= current_start:
            break
        current_start = last_t + 60000
        time.sleep(0.2)
        
    if all_candles:
        df = pd.DataFrame(all_candles, columns=['t','o','h','l','c','v','T','qav','n','tbv','tqav','i'])
        df['datetime'] = pd.to_datetime(df['t'], unit='ms')
        df.set_index('datetime', inplace=True)
        df = df[['c']].rename(columns={'c': 'close'})
        df['close'] = df['close'].astype(float)
        return df
    return pd.DataFrame()

def fetch_dydx(coin: str, start_dt: datetime, end_dt: datetime):
    # dYdX goes backwards from toISO
    all_candles = []
    current_to = end_dt.replace(microsecond=0).isoformat() + 'Z'
    start_iso = start_dt.replace(microsecond=0).isoformat() + 'Z'
    
    while True:
        url = f"{DYDX_API_URL}/{coin}"
        params = {'resolution': '1MIN', 'toISO': current_to, 'limit': 100}
        res = requests.get(url, params=params)
        if res.status_code != 200:
            print(f"dYdX {coin} error: {res.text}")
            break
        data = res.json()
        candles = data.get('candles', [])
        if not candles:
            break
        
        # dYdX candles array is ordered from newest to oldest
        all_candles.extend(candles)
        
        last_startedAt = candles[-1]['startedAt']
        if last_startedAt <= start_iso:
            break
        
        # Next 'toISO' is the oldest candle minus 1 millisecond
        dt = datetime.fromisoformat(last_startedAt.replace('Z','+00:00')) - timedelta(milliseconds=1)
        current_to = dt.replace(tzinfo=None).isoformat() + 'Z'
        time.sleep(0.5)

    if all_candles:
        df = pd.DataFrame(all_candles)
        # Filters to make sure we don't include too old
        df = df[df['startedAt'] >= start_iso]
        df['datetime'] = pd.to_datetime(df['startedAt'])
        # strip tz info for consistency with others 
        df['datetime'] = df['datetime'].dt.tz_localize(None) 
        df.set_index('datetime', inplace=True)
        df.sort_index(inplace=True)
        df = df[['close']].astype(float)
        return df
    return pd.DataFrame()

def main():
    parser = argparse.ArgumentParser(description="Fetch 1m OHLCV data from Hyperliquid and other exchanges")
    parser.add_argument("--days", type=int, default=60, help="Number of days of history to fetch (default: 60)")
    parser.add_argument("--all-exchanges", action="store_true", help="Fetch from all exchanges (Hyperliquid, Aster, dYdX)")
    args = parser.parse_args()

    os.makedirs("data", exist_ok=True)
    
    end_dt = datetime.now(timezone.utc).replace(tzinfo=None)
    start_dt = end_dt - timedelta(days=args.days)
    
    start_time_ms = int(start_dt.timestamp() * 1000)
    end_time_ms = int(end_dt.timestamp() * 1000)
    
    # XAUT on Hyperliquid uses internal index @182 (not "XAUT" by name).
    platforms = {
        "Hyperliquid": {"PAXG": "PAXG", "XAUT": "@182"},
    }

    if args.all_exchanges:
        platforms["Aster"] = {"PAXG": "PAXGUSDT", "XAUT": "XAUUSDT"}
        platforms["dYdX"] = {"PAXG": "PAXG-USD", "XAUT": "XAUT-USD"}

    print(f"Note: Hyperliquid candleSnapshot is capped at 5000 candles (~3.5 days of 1m data).")
    
    if not args.all_exchanges:
        print(f"HL-only mode. Use --all-exchanges to also fetch Aster + dYdX.")
    print(f"Fetching data from {start_dt} to {end_dt} UTC ({args.days} days)")
    
    for platform, coins in platforms.items():
        for pretty_name, ticker in coins.items():
            print(f"--- Fetching {platform} {pretty_name} ({ticker}) ---")
            df = None
            if platform == "Hyperliquid":
                df = fetch_hyperliquid(ticker, start_time_ms, end_time_ms)
            elif platform == "Aster":
                df = fetch_aster(ticker, start_time_ms, end_time_ms)
            elif platform == "dYdX":
                df = fetch_dydx(ticker, start_dt, end_dt)
                
            if df is not None and not df.empty:
                df = df[~df.index.duplicated(keep='last')] # Dedup
                filename = f"data/{platform}_{pretty_name}_1m_{args.days}d.csv"
                df.to_csv(filename)
                print(f"Saved {len(df)} rows to {filename}")
            else:
                print(f"Failed to fetch {platform} {pretty_name}")

if __name__ == "__main__":
    main()
