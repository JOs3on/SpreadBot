"""
PAXG / XAUT Tick Logger (Hyperliquid Only)
===========================================
Connects to Hyperliquid WebSocket, subscribes to l2Book for PAXG and @182 (XAUT),
and logs every tick's mid-price to CSV for future backtesting.

Usage:
  python cointegration/tick_logger.py

Data logged per tick:
  timestamp_ms, PAXG_bid, PAXG_ask, PAXG_mid, PAXG_bid_sz, PAXG_ask_sz,
                  XAUT_bid, XAUT_ask, XAUT_mid, XAUT_bid_sz, XAUT_ask_sz

Stop with Ctrl+C — CSV is flushed on each tick and closed cleanly.
"""

import asyncio
import json
import websockets
import ssl
import time
import csv
import os
from datetime import datetime

# ============================================================
#  CONFIGURATION
# ============================================================

HL_WS_URL = "wss://api.hyperliquid.xyz/ws"
COINS = ["PAXG", "@182"]                      # @182 = XAUT spot
LOG_DIR = "logs"
TICK_LOG = os.path.join(LOG_DIR, f"hl_ticks_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")
CSV_HEADER = [
    "timestamp_ms", "timestamp_iso",
    "PAXG_bid", "PAXG_ask", "PAXG_mid", "PAXG_bid_sz", "PAXG_ask_sz",
    "XAUT_bid", "XAUT_ask", "XAUT_mid", "XAUT_bid_sz", "XAUT_ask_sz",
]

# ============================================================
#  GLOBAL STATE
# ============================================================

# Store latest tick per coin: { coin: {bid, ask, bid_sz, ask_sz, mid} }
latest = {coin: None for coin in COINS}
# Dirty flags: set True when a coin gets a fresh tick, reset to False after log_tick writes both
dirty = {coin: False for coin in COINS}

csv_file = None
csv_writer = None
tick_count = 0
last_status = 0


def init_csv():
    global csv_file, csv_writer
    os.makedirs(LOG_DIR, exist_ok=True)
    csv_file = open(TICK_LOG, "a", newline="")
    csv_writer = csv.writer(csv_file)
    csv_writer.writerow(CSV_HEADER)
    csv_file.flush()
    print(f"📝 Logging ticks to: {TICK_LOG}")


def log_tick():
    """Write one row to CSV when both PAXG and XAUT have been updated since the last write.
    This prevents logging rows where one side is stale and the other is fresh,
    which would create misleading spread observations."""
    global tick_count, last_status

    # Only log when both coins have received a fresh tick since the last log
    if not dirty["PAXG"] or not dirty["@182"]:
        return

    if latest["PAXG"] is None or latest["@182"] is None:
        return

    now_ms = int(time.time() * 1000)
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    p = latest["PAXG"]
    x = latest["@182"]

    row = [
        now_ms, now_iso,
        p["bid"], p["ask"], p["mid"], p["bid_sz"], p["ask_sz"],
        x["bid"], x["ask"], x["mid"], x["bid_sz"], x["ask_sz"],
    ]
    csv_writer.writerow(row)
    csv_file.flush()
    tick_count += 1

    # Reset dirty flags — both sides have been logged
    dirty["PAXG"] = False
    dirty["@182"] = False

    if time.time() - last_status >= 60:
        last_status = time.time()
        spread_bps = (p["mid"] - x["mid"]) / x["mid"] * 10000 if x["mid"] else 0
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {tick_count} ticks logged | "
              f"PAXG: {p['mid']:.2f}  XAUT: {x['mid']:.2f}  "
              f"Spread: {spread_bps:+.1f} bps")


def process_l2book(data):
    """Parse a Hyperliquid l2Book update into latest[coin]."""
    try:
        coin = data["data"]["coin"]
        if coin not in latest:
            return

        levels = data["data"]["levels"]
        best_bid = float(levels[0][0]["px"])
        best_bid_sz = float(levels[0][0]["sz"])
        best_ask = float(levels[1][0]["px"])
        best_ask_sz = float(levels[1][0]["sz"])
        mid = (best_bid + best_ask) / 2

        latest[coin] = {
            "bid": best_bid,
            "ask": best_ask,
            "mid": mid,
            "bid_sz": best_bid_sz,
            "ask_sz": best_ask_sz,
        }
        dirty[coin] = True
        log_tick()
    except (KeyError, IndexError, ValueError):
        pass


def log_reconnect():
    """Write a sentinel row marking a reconnection event for downstream filtering."""
    global dirty
    now_ms = int(time.time() * 1000)
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    empty = [""] * (len(CSV_HEADER) - 2)
    csv_writer.writerow([now_ms, now_iso, "RECONNECT"] + empty)
    csv_file.flush()
    # Reset dirty flags — first ticks after reconnect should both arrive before logging
    dirty = {coin: False for coin in COINS}


async def run():
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE

    while True:
        try:
            async with websockets.connect(
                HL_WS_URL, ssl=ssl_ctx, ping_interval=30, ping_timeout=10
            ) as ws:
                print("✅ Connected to Hyperliquid WebSocket")

                # Subscribe to both coins
                for coin in COINS:
                    sub = {"method": "subscribe", "subscription": {"type": "l2Book", "coin": coin}}
                    await ws.send(json.dumps(sub))
                    print(f"   Subscribed to l2Book:{coin}")

                # Log reconnect marker for downstream stale-tick filtering
                log_reconnect()

                print("🟢 Live tick logging started. Press Ctrl+C to stop.\n")

                while True:
                    msg = await ws.recv()
                    data = json.loads(msg)
                    if "channel" in data and data["channel"] == "l2Book":
                        process_l2book(data)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"⚠️  WebSocket error: {e}. Reconnecting in 5s...")
            await asyncio.sleep(5)


def cleanup():
    global csv_file
    if csv_file:
        csv_file.close()
        print(f"\n📁 Logged {tick_count} ticks to {TICK_LOG}")


async def main():
    init_csv()
    try:
        await run()
    except KeyboardInterrupt:
        print("\n🛑 Tick logger stopped by user.")
    finally:
        cleanup()


if __name__ == "__main__":
    asyncio.run(main())
