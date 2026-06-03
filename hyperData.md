<img src="https://r2cdn.perplexity.ai/pplx-full-logo-primary-dark%402x.png" style="height:64px;margin-right:32px"/>

# what api can i use to get historical data on a hyperliquid pair in 1min candles?

Hyperliquid's official Info API provides historical 1-minute OHLCV candles for any trading pair via the `candleSnapshot` endpoint. This is the primary public API for this data, supporting intervals like "1m" and covering both perpetuals (e.g., "BTC") and spot pairs (e.g., "@107").[^1][^2][^3]

## Endpoint Details

POST to `https://api.hyperliquid.xyz/info` with JSON body:

```
{
  "type": "candleSnapshot",
  "req": {
    "coin": "BTC",  // Pair symbol, e.g., "BTC" or "@107" for spot
    "interval": "1m",
    "startTime": 1715700000000,  // Unix ms, inclusive
    "endTime": 1715786400000     // Unix ms, inclusive
  }
}
```

Responses return up to 5000 recent candles per call; paginate by using the last `t` (open time) as the next `startTime`.[^4][^1]

## Limitations

Only the most recent 5000 candles are available, so older data requires multiple paginated requests. For deeper history, third-party providers like Dwellir offer 1m candles via REST/WS.[^3][^1]

## Example Response

```
[
  {
    "t": 1681923600000,  // Open time (ms)
    "T": 1681924499999,  // Close time (ms)
    "o": "29295.0",      // Open
    "h": "29309.0",      // High
    "l": "29250.0",      // Low
    "c": "29258.0",      // Close
    "v": "0.98639",      // Volume
    "n": 189             // Trades
  }
]
```

What specific Hyperliquid pair (e.g., BTC or a spot ID) are you targeting?
<span style="display:none">[^10][^11][^12][^13][^5][^6][^7][^8][^9]</span>

<div align="center">⁂</div>

[^1]: https://www.dwellir.com/docs/hyperliquid/ohlcv-data

[^2]: https://www.quicknode.com/docs/hyperliquid/info-endpoints/candleSnapshot

[^3]: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint

[^4]: https://docs.chainstack.com/reference/hyperliquid-info-candle-snapshot

[^5]: https://hyperliquid.gitbook.io/hyperliquid-docs/historical-data

[^6]: https://www.0xarchive.io/docs/hyperliquid-historical-data-api/

[^7]: https://quantpylib.hangukquant.com/wrappers/hyperliquid/

[^8]: https://hexdocs.pm/hyperliquid/Hyperliquid.Api.Info.html

[^9]: https://www.dwellir.com/docs/hyperliquid/historical-data

[^10]: https://hyperpc.app/blog/hyperliquid-data-api-explained

[^11]: https://github.com/moondevonyt/Hyperliquid-Data-Layer-API/blob/main/examples/README.md

[^12]: https://www.reddit.com/r/algotrading/comments/1lt1i87/best_api_for_free_historical_one_minute_ohlc_data/

[^13]: https://github.com/moondevonyt/Hyperliquid-Data-Layer-API/blob/main/README.md

