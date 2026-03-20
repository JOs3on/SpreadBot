import asyncio
import json
import websockets
import time
import math
import ssl

# --- COINTEGRATION PARAMETERS ---
BETA = 1.0053
ALPHA = -0.0356

HISTORICAL_MEAN = 0.0000 
HISTORICAL_STD = 0.0052  

TOKEN_1_NAME = "PAXG"
TOKEN_2_NAME = "@182"

prices = {
    TOKEN_1_NAME: None,
    TOKEN_2_NAME: None
}

# --- STATE MACHINE FOR 15s DISLOCATION ---
THRESHOLD_Z = 2.0
HYSTERESIS_Z = 1.8
dislocation_active = False
dislocation_start_time = 0

def calculate_spread():
    global dislocation_active, dislocation_start_time
    
    if prices[TOKEN_1_NAME] is None or prices[TOKEN_2_NAME] is None:
        return
        
    paxg_price = prices[TOKEN_1_NAME]
    xaut_price = prices[TOKEN_2_NAME]
    
    ln_paxg = math.log(paxg_price)
    ln_xaut = math.log(xaut_price)
    
    spread = ln_paxg - (BETA * ln_xaut) - ALPHA
    z_score = (spread - HISTORICAL_MEAN) / HISTORICAL_STD
    
    timestamp = time.strftime("%H:%M:%S")
    color = "\033[92m" if z_score > 0 else "\033[91m"
    reset = "\033[0m"
    
    print(f"[{timestamp}] PAXG: {paxg_price:.2f} | XAUT: {xaut_price:.2f} | Spread: {spread*10000:.2f} bps | Z-Score: {color}{z_score:.2f}{reset}")

    # Track 15-second logic
    abs_z = abs(z_score)
    current_time = time.time()
    
    if not dislocation_active and abs_z >= THRESHOLD_Z:
        dislocation_active = True
        dislocation_start_time = current_time
        direction = "PAXG Rich" if z_score > 0 else "PAXG Cheap"
        print(f"\n[!] \033[93mDislocation detected ({direction}). Timer started...\033[0m")
        
    elif dislocation_active:
        if abs_z < HYSTERESIS_Z:
            dislocation_active = False
            dislocation_start_time = 0
            print(f"\n[-] \033[90mSpread reverted (Z={z_score:.2f}). Timer reset.\033[0m")
        else:
            elapsed = current_time - dislocation_start_time
            if elapsed >= 15:
                direction = "SHORT PAXG / LONG XAUT" if z_score > 0 else "LONG PAXG / SHORT XAUT"
                print(f"\n[***] \033[95m>>> TRADE SIGNAL: {elapsed:.1f}s above {THRESHOLD_Z} sigma. Execute: {direction} <<<\033[0m")
                # In prod, we would fire the trade execution payload here, and prevent it firing repeatedly.
                dislocation_active = False # Reset to avoid spamming the log

async def handle_message(message):
    data = json.loads(message)
    if "channel" in data and data["channel"] == "l2Book":
        coin = data["data"]["coin"]
        try:
            best_bid = float(data["data"]["levels"][0][0]["px"])
            best_ask = float(data["data"]["levels"][1][0]["px"])
            mid_price = (best_bid + best_ask) / 2
            
            if prices[coin] != mid_price:
                prices[coin] = mid_price
                calculate_spread()
        except (KeyError, IndexError):
            pass

async def subscribe_hyperliquid():
    uri = "wss://api.hyperliquid.xyz/ws"
    
    # Disable SSL cert verification which causes errors on some Mac environments
    ssl_context = ssl.create_default_context()
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE
    
    async with websockets.connect(uri, ssl=ssl_context) as websocket:
        print("Connected to Hyperliquid WebSocket.")
        sub_paxg = {"method": "subscribe", "subscription": {"type": "l2Book", "coin": TOKEN_1_NAME}}
        sub_xaut = {"method": "subscribe", "subscription": {"type": "l2Book", "coin": TOKEN_2_NAME}}
        await websocket.send(json.dumps(sub_paxg))
        await websocket.send(json.dumps(sub_xaut))
        print(f"Subscribed. Waiting for data...\n")
        
        while True:
            try:
                message = await websocket.recv()
                await handle_message(message)
            except Exception as e:
                print(f"Error processing message: {e}")
                break

async def main():
    while True:
        try:
            await subscribe_hyperliquid()
        except Exception as e:
            print(f"WebSocket Error: {e}")
            await asyncio.sleep(5)

if __name__ == "__main__":
    try:
        import pandas as pd
        import numpy as np
        paxg = pd.read_csv("data/PAXG_1m_30d.csv")['c'].values
        xaut = pd.read_csv("data/XAUT_1m_30d.csv")['c'].values
        # Match lengths to compute spread historic cleanly
        min_len = min(len(paxg), len(xaut))
        spread_arr = np.log(paxg[-min_len:]) - BETA * np.log(xaut[-min_len:]) - ALPHA
        HISTORICAL_MEAN = np.mean(spread_arr)
        HISTORICAL_STD = np.std(spread_arr)
        print(f"Loaded historic params -> Mean: {HISTORICAL_MEAN:.6f}, Std: {HISTORICAL_STD:.6f}")
    except Exception as e:
        print(f"Could not calculate dynamic historic parameters: {e}. Using hardcoded fallback.")

    print(f"Using BETA={BETA}, ALPHA={ALPHA}")
    asyncio.run(main())
