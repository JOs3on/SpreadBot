import asyncio
import websockets
import json
import ssl

async def test_aster():
    ssl_context = ssl.create_default_context()
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE
    
    uri = "wss://fstream.asterdex.com/ws"
    print(f"Connecting to {uri}...")
    try:
        async with websockets.connect(uri, ssl=ssl_context) as ws:
            print("Connected!")
            
            # Send the subscribe message
            sub_msg = {"method": "SUBSCRIBE", "params": ["xauusdt@bookTicker"], "id": 1}
            await ws.send(json.dumps(sub_msg))
            
            for _ in range(3):
                msg = await asyncio.wait_for(ws.recv(), timeout=5.0)
                print(msg)
    except Exception as e:
        print(f"Connection failed: {e}")

if __name__ == "__main__":
    asyncio.run(test_aster())
