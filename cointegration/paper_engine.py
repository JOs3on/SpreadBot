"""
SpreadBot Phase 4 — Paper Trading Engine
==========================================
Multi-pair, multi-leverage, multi-strategy paper trading engine with:
  - Real-time WebSocket feeds (Aster, dYdX)
  - Rolling Z-score per pair
  - Full exit condition state machine (from backtester v2)
  - Leverage with margin ratio tracking & MARGIN_CALL detection
  - Kelly / Fixed / Compound position sizing
  - Fee simulation at configurable bps
  - Risk guardrails: max drawdown, daily loss limit, consecutive loss limit
  - Per-strategy JSON + CSV trade logging
  - Per-strategy equity curve tracking
  - Graceful shutdown with state persistence

Usage:
    python cointegration/paper_engine.py --config engine_config.json

Or with inline args (single strategy):
    python cointegration/paper_engine.py --paxg-exchange aster --xaut-exchange aster \
        --leverage 5.0 --sizing kelly --entry-z 0.5 --exit-z 0.0
"""

import asyncio
import json
import time
import math
import ssl
import csv
import os
import sys
import signal
import argparse
import traceback
import urllib.request
import numpy as np
from datetime import datetime, timezone
from collections import deque
from dataclasses import dataclass, field, asdict
from typing import Optional, Dict, List, Any
try:
    import websockets
except ImportError:
    print("ERROR: websockets package required. Install: pip install websockets")
    sys.exit(1)

# ══════════════════════════════════════════════════════════════════════════
#  CONFIGURATION DATACLASSES
# ══════════════════════════════════════════════════════════════════════════

@dataclass
class RiskLimits:
    """Risk guardrails per strategy. When any trigger, the strategy halts."""
    max_drawdown_pct: float = 20.0       # Stop if equity drops this % from peak
    daily_loss_pct: float = 5.0           # Stop if daily P&L drops below this %
    consecutive_loss_limit: int = 10      # Stop after N consecutive losing trades
    max_leverage: float = 10.0            # Max allowed leverage (safety cap)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "RiskLimits":
        return cls(**{k: d.get(k, v) for k, v in cls().to_dict().items()})


@dataclass
class StrategyConfig:
    """Single strategy instance configuration."""
    id: str                                     # Unique strategy ID
    # Pair definition
    paxg_exchange: str = "aster"                # "aster" | "dydx"
    xaut_exchange: str = "aster"                # "aster" | "dydx"
    paxg_ticker: str = "PAXGUSDT"               # Exchange-specific ticker
    xaut_ticker: str = "XAUUSDT"                # Exchange-specific ticker
    # Strategy params
    entry_z: float = 0.5
    exit_z: float = 0.0
    max_hold_min: int = 240
    stop_loss_z: float = 5.0
    hysteresis_z: float = 0.3
    hold_seconds: int = 15                      # Confirmation hold before entry
    rolling_window_min: int = 120               # Rolling window for Z-score
    # Risk & sizing
    leverage: float = 1.0
    sizing: str = "fixed"                       # "fixed" | "kelly" | "compound"
    position_value: float = 1000.0              # Notional per trade (fixed mode)
    fees_bps: float = 5.0                       # Round-trip fee in bps
    initial_balance: float = 10000.0
    # Risk guardrails
    risk: RiskLimits = field(default_factory=RiskLimits)
    # Cointegration (populated from backtester / auto-detected)
    beta: float = 1.0
    alpha: float = 0.0
    # State
    enabled: bool = True

    def to_dict(self) -> dict:
        d = asdict(self)
        d["risk"] = self.risk.to_dict()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "StrategyConfig":
        risk = RiskLimits.from_dict(d.get("risk", {}))
        return cls(
            id=d["id"],
            paxg_exchange=d.get("paxg_exchange", "aster"),
            xaut_exchange=d.get("xaut_exchange", "aster"),
            paxg_ticker=d.get("paxg_ticker", "PAXGUSDT"),
            xaut_ticker=d.get("xaut_ticker", "XAUUSDT"),
            entry_z=d.get("entry_z", 0.5),
            exit_z=d.get("exit_z", 0.0),
            max_hold_min=d.get("max_hold_min", 240),
            stop_loss_z=d.get("stop_loss_z", 5.0),
            hysteresis_z=d.get("hysteresis_z", 0.3),
            hold_seconds=d.get("hold_seconds", 15),
            rolling_window_min=d.get("rolling_window_min", 120),
            leverage=d.get("leverage", 1.0),
            sizing=d.get("sizing", "fixed"),
            position_value=d.get("position_value", 1000.0),
            fees_bps=d.get("fees_bps", 5.0),
            initial_balance=d.get("initial_balance", 10000.0),
            risk=risk,
            beta=d.get("beta", 1.0),
            alpha=d.get("alpha", 0.0),
            enabled=d.get("enabled", True),
        )


@dataclass
class EngineConfig:
    """Top-level engine configuration."""
    strategies: List[StrategyConfig] = field(default_factory=list)
    log_dir: str = "logs"
    status_interval_sec: int = 60

    def to_dict(self) -> dict:
        return {
            "strategies": [s.to_dict() for s in self.strategies],
            "log_dir": self.log_dir,
            "status_interval_sec": self.status_interval_sec,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "EngineConfig":
        return cls(
            strategies=[StrategyConfig.from_dict(s) for s in d.get("strategies", [])],
            log_dir=d.get("log_dir", "logs"),
            status_interval_sec=d.get("status_interval_sec", 60),
        )

    @classmethod
    def from_file(cls, path: str) -> "EngineConfig":
        with open(path, "r") as f:
            return cls.from_dict(json.load(f))

    def save(self, path: str):
        with open(path, "w") as f:
            json.dump(self.to_dict(), f, indent=2)


# ══════════════════════════════════════════════════════════════════════════
#  PRICE FEED — Thread-safe shared price dictionary
# ══════════════════════════════════════════════════════════════════════════

class PriceFeed:
    """
    Global price state shared across all strategy instances.
    Keyed by (exchange, ticker) -> mid_price (float).
    Thread-safe via asyncio single-threaded concurrency.
    """
    def __init__(self):
        self._prices: Dict[str, float] = {}
        self._update_times: Dict[str, float] = {}

    def _key(self, exchange: str, ticker: str) -> str:
        return f"{exchange}:{ticker}"

    def update(self, exchange: str, ticker: str, bid: float, ask: float):
        mid = (bid + ask) / 2.0
        key = self._key(exchange, ticker)
        self._prices[key] = mid
        self._update_times[key] = time.time()

    def get(self, exchange: str, ticker: str) -> Optional[float]:
        return self._prices.get(self._key(exchange, ticker))

    def get_pair(self, paxg_ex: str, paxg_tk: str, xaut_ex: str, xaut_tk: str):
        """Return (paxg_price, xaut_price) or (None, None)."""
        p = self.get(paxg_ex, paxg_tk)
        x = self.get(xaut_ex, xaut_tk)
        return p, x

    def has_stale(self, exchange: str, ticker: str, max_age_sec: float = 30.0) -> bool:
        key = self._key(exchange, ticker)
        last = self._update_times.get(key, 0)
        return (time.time() - last) > max_age_sec

    def all_present(self, *keys) -> bool:
        """Check if all exchange:ticker pairs have data."""
        for ex, tk in keys:
            if self.get(ex, tk) is None:
                return False
        return True


# ══════════════════════════════════════════════════════════════════════════
#  WEBSOCKET FEEDS
# ══════════════════════════════════════════════════════════════════════════

class AsterFeed:
    """
    Aster Exchange WebSocket feed.
    Uses markPrice stream (Binance-style) because bookTicker is dead for
    illiquid tickers like PAXGUSDT. markPrice updates every second
    regardless of trade activity.
    """

    WS_URL = "wss://fstream.asterdex.com/ws"

    def __init__(self, price_feed: PriceFeed):
        self.feed = price_feed
        self.tickers: List[str] = []
        self._mark_price_streams: Dict[str, str] = {}  # ticker -> stream name

    def add_ticker(self, ticker: str, use_mark_price: bool = True):
        if ticker not in self.tickers:
            self.tickers.append(ticker)
            if use_mark_price:
                self._mark_price_streams[ticker] = f"{ticker.lower()}@markPrice"

    async def run(self):
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE

        while True:
            try:
                async with websockets.connect(self.WS_URL, ssl=ssl_ctx) as ws:
                    # Subscribe to markPrice for all tickers (works even when order book is dead)
                    streams = list(self._mark_price_streams.values())
                    if not streams:
                        # Fallback to bookTicker for any ticker not using markPrice
                        streams = [f"{t.lower()}@bookTicker" for t in self.tickers
                                   if t not in self._mark_price_streams]
                    sub = {"method": "SUBSCRIBE", "params": streams, "id": 1}
                    await ws.send(json.dumps(sub))
                    mode = "markPrice" if self._mark_price_streams else "bookTicker"
                    print(f"  📡 Aster connected ({', '.join(self.tickers)}) via {mode}")

                    async for raw in ws:
                        try:
                            data = json.loads(raw)
                            event_type = data.get("e", "")

                            if event_type == "markPriceUpdate":
                                symbol = data.get("s", "")
                                mark = float(data["p"])
                                # Use mark price as both bid and ask (mid = mark)
                                for tk in self.tickers:
                                    if tk.upper() == symbol.upper():
                                        self.feed.update("aster", tk, mark, mark)
                                        break

                            elif event_type == "bookTicker":
                                symbol = data.get("s", "")
                                bid = float(data["b"])
                                ask = float(data["a"])
                                for tk in self.tickers:
                                    if tk.upper() == symbol.upper():
                                        self.feed.update("aster", tk, bid, ask)
                                        break
                        except (json.JSONDecodeError, KeyError, ValueError):
                            pass
            except Exception as e:
                print(f"  ⚠️  Aster WS disconnected: {e}. Reconnecting in 5s...")
            await asyncio.sleep(5)


class DydxFeed:
    """dYdX v4 WebSocket feed (orderbook channel)."""

    WS_URL = "wss://indexer.dydx.trade/v4/ws"

    def __init__(self, price_feed: PriceFeed):
        self.feed = price_feed
        self.tickers: List[str] = []

    def add_ticker(self, ticker: str):
        if ticker not in self.tickers:
            self.tickers.append(ticker)

    async def run(self):
        while True:
            try:
                async with websockets.connect(self.WS_URL) as ws:
                    for tk in self.tickers:
                        sub = {
                            "type": "subscribe",
                            "channel": "v4_orderbook",
                            "id": tk,
                        }
                        await ws.send(json.dumps(sub))
                    print(f"  📡 dYdX connected ({', '.join(self.tickers)})")

                    async for raw in ws:
                        try:
                            data = json.loads(raw)
                            if data.get("channel") == "v4_orderbook":
                                tk = data.get("id", "")
                                contents = data.get("contents", {})
                                bids = contents.get("bids", [])
                                asks = contents.get("asks", [])
                                if bids and asks:
                                    bid = float(bids[0][0])
                                    ask = float(asks[0][0])
                                    self.feed.update("dydx", tk, bid, ask)
                        except (json.JSONDecodeError, KeyError, ValueError, IndexError):
                            pass
            except Exception as e:
                print(f"  ⚠️  dYdX WS disconnected: {e}. Reconnecting in 5s...")
            await asyncio.sleep(5)


# ══════════════════════════════════════════════════════════════════════════
#  REST API POLLING FALLBACK
# ══════════════════════════════════════════════════════════════════════════

class AsterRestPoller:
    """
    REST API fallback for tickers when WebSocket is unavailable.
    Uses /premiumIndex endpoint which returns markPrice (updated every second
    regardless of trade activity), unlike /ticker/price which returns
    last-trade price and goes stale on illiquid markets like PAXG.
    Uses asyncio.to_thread() to avoid blocking the event loop.
    """

    REST_URL = "https://fapi.asterdex.com/fapi/v1/premiumIndex"

    def __init__(self, price_feed: PriceFeed, tickers: List[str], interval: float = 5.0):
        self.feed = price_feed
        self.tickers = tickers
        self.interval = interval
        self._ssl_ctx = ssl.create_default_context()
        self._ssl_ctx.check_hostname = False
        self._ssl_ctx.verify_mode = ssl.CERT_NONE
        self._consecutive_failures: Dict[str, int] = {}

    async def _poll_single(self, ticker: str) -> Optional[float]:
        """Poll REST API for a single ticker (non-blocking via thread executor)."""
        try:
            url = f"{self.REST_URL}?symbol={ticker}"
            req = urllib.request.Request(url, headers={"User-Agent": "SpreadBot/1.0"})
            loop = asyncio.get_running_loop()
            # Run blocking HTTP call in thread pool to avoid freezing event loop
            resp_data = await loop.run_in_executor(
                None,
                lambda: urllib.request.urlopen(req, timeout=3, context=self._ssl_ctx).read()
            )
            data = json.loads(resp_data)
            # premiumIndex returns {"symbol":"PAXGUSDT","markPrice":"4533.28",...}
            mark_price = float(data.get("markPrice", data.get("price", 0)))
            if mark_price > 0:
                self.feed.update("aster", ticker, mark_price, mark_price)
                self._consecutive_failures[ticker] = 0
                return mark_price
        except Exception as e:
            self._consecutive_failures[ticker] = self._consecutive_failures.get(ticker, 0) + 1
            if self._consecutive_failures[ticker] <= 1 or self._consecutive_failures[ticker] % 30 == 0:
                print(f"  ⚠️  Aster REST poll failed for {ticker} "
                      f"(#{self._consecutive_failures[ticker]}): {e}")
        return None

    async def run(self):
        """Continuously poll REST API for configured tickers."""
        print(f"  🔄 Aster REST polling started for: {', '.join(self.tickers)} (every {self.interval:.0f}s)")
        while True:
            for tk in self.tickers:
                # Only poll if the WS feed hasn't updated recently (stale > 2x interval)
                if self.feed.has_stale("aster", tk, max_age_sec=self.interval * 2):
                    await self._poll_single(tk)
            await asyncio.sleep(self.interval)


# ══════════════════════════════════════════════════════════════════════════
#  SPREAD ENGINE — Rolling Z-score per pair
# ══════════════════════════════════════════════════════════════════════════

class SpreadEngine:
    """Maintains rolling spread window and computes dynamic Z-score."""

    def __init__(self, cfg: StrategyConfig):
        self.cfg = cfg
        window_samples = max((cfg.rolling_window_min * 60) // max(cfg.hold_seconds, 1), 10)
        self.spreads: deque = deque(maxlen=window_samples)
        self.last_sample_time: float = 0.0
        self._cached_z: Optional[float] = None
        self._cached_spread: Optional[float] = None
        self._last_added_spread: Optional[float] = None

    def compute_spread(self, paxg_px: float, xaut_px: float) -> Optional[float]:
        try:
            return math.log(paxg_px) - self.cfg.beta * math.log(xaut_px) - self.cfg.alpha
        except (ValueError, ZeroDivisionError):
            return None

    def update(self, spread: float, now: float) -> Optional[float]:
        """
        Add spread sample if interval elapsed, then recompute Z-score.
        Key fix: Z-score is cached between bar updates to prevent
        micro-oscillations from intra-bar price noise.
        Returns Z-score or None if warming up.
        """
        bar_elapsed = (now - self.last_sample_time) >= self.cfg.hold_seconds

        if bar_elapsed:
            self.spreads.append(spread)
            self.last_sample_time = now
            self._last_added_spread = spread

            # Recompute Z-score on new bar only.
            # Require meaningful window size: at least half the intended rolling window
            # or 60 samples minimum (30 min @ 30s bars), whichever is larger.
            min_warmup = max(self.spreads.maxlen // 2, 60)
            if len(self.spreads) < min_warmup:
                self._cached_z = None
                return None

            arr = np.array(self.spreads)
            mean = float(np.mean(arr))
            std = float(np.std(arr))
            if std == 0:
                self._cached_z = None
                return None

            # Z-score of the latest spread vs the window
            self._cached_z = (spread - mean) / std

        # Return cached Z between bar updates (no intra-bar recomputation)
        return self._cached_z

    def seed_historical(self, paxg_prices: List[float], xaut_prices: List[float]):
        """Seed the rolling window with historical price data."""
        for px, xx in zip(paxg_prices, xaut_prices):
            sp = self.compute_spread(px, xx)
            if sp is not None:
                self.spreads.append(sp)
        if len(self.spreads) > 0:
            self._last_added_spread = self.spreads[-1]


# ══════════════════════════════════════════════════════════════════════════
#  PAPER ACCOUNT — Balance, positions, equity curve, P&L
# ══════════════════════════════════════════════════════════════════════════

@dataclass
class Position:
    id: int
    direction: str                    # "SHORT_PAXG" or "LONG_PAXG"
    entry_time: float
    entry_dt: str
    entry_paxg: float
    entry_xaut: float
    entry_z: float
    notional: float
    leverage: float
    mae_pct: float = 0.0
    mfe_pct: float = 0.0
    max_mae_pct: float = 0.0          # Worst excursion (for margin check)

    def unrealized_pnl_pct(self, paxg_px: float, xaut_px: float, beta: float) -> float:
        """Return gross unrealized PnL as percentage of notional."""
        if self.direction == "SHORT_PAXG":
            paxg_ret = (self.entry_paxg - paxg_px) / self.entry_paxg
            xaut_ret = (xaut_px - self.entry_xaut) / self.entry_xaut
        else:
            paxg_ret = (paxg_px - self.entry_paxg) / self.entry_paxg
            xaut_ret = (self.entry_xaut - xaut_px) / self.entry_xaut
        return ((paxg_ret + beta * xaut_ret) / (1.0 + beta)) * self.leverage * 100.0


class PaperAccount:
    """Per-strategy paper account with full P&L, equity curve, and fee tracking."""

    def __init__(self, cfg: StrategyConfig, logger: "TradeLogger"):
        self.cfg = cfg
        self.logger = logger
        self.balance: float = cfg.initial_balance
        self.initial_balance: float = cfg.initial_balance
        self.peak_balance: float = cfg.initial_balance
        self.position: Optional[Position] = None
        self.trade_count: int = 0
        self.wins: int = 0
        self.losses: int = 0
        self.consecutive_losses: int = 0
        self.total_pnl: float = 0.0
        self.total_fees: float = 0.0
        # Daily tracking
        self.daily_pnl: float = 0.0
        self.current_day: str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        # Equity curve (sampled on close and periodically)
        self.equity_curve: List[dict] = []
        # Kelly tracking
        self.kelly_f: float = 0.25
        self.trade_returns: List[float] = []

    @property
    def max_drawdown_pct(self) -> float:
        if self.peak_balance <= 0:
            return 100.0
        return (self.peak_balance - self.balance) / self.peak_balance * 100.0

    @property
    def win_rate(self) -> float:
        return (self.wins / self.trade_count * 100.0) if self.trade_count else 0.0

    def determine_size(self) -> float:
        """Calculate position notional based on sizing mode."""
        if self.cfg.sizing == "fixed":
            return self.cfg.position_value
        elif self.cfg.sizing == "compound":
            return self.balance
        elif self.cfg.sizing == "kelly":
            # Half-Kelly with cap at 50% of equity
            fraction = max(0.05, min(self.kelly_f, 0.5))
            return max(fraction * self.balance, self.cfg.position_value * 0.1)
        return self.cfg.position_value

    def open_position(self, direction: str, paxg_px: float, xaut_px: float, z_score: float):
        if self.position is not None:
            return
        notional = min(self.determine_size(), self.balance * 0.95)  # Don't exceed 95% equity
        self.position = Position(
            id=self.trade_count + 1,
            direction=direction,
            entry_time=time.time(),
            entry_dt=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
            entry_paxg=paxg_px,
            entry_xaut=xaut_px,
            entry_z=z_score,
            notional=notional,
            leverage=self.cfg.leverage,
        )

    def close_position(self, paxg_px: float, xaut_px: float, z_score: float,
                       reason: str) -> Optional[dict]:
        if self.position is None:
            return None

        pos = self.position
        hold_secs = time.time() - pos.entry_time

        # Gross PnL (already includes leverage via unrealized_pnl_pct)
        gross_pnl_pct = pos.unrealized_pnl_pct(paxg_px, xaut_px, self.cfg.beta)
        # Fee: fees_bps / 100 = percentage points of notional
        # 32 bps = 0.32% round-trip (0.08% open + 0.08% close per leg)
        fee_pct = self.cfg.fees_bps / 100.0
        net_pnl_pct = gross_pnl_pct - fee_pct
        net_pnl_dollars = net_pnl_pct / 100.0 * pos.notional

        # Update balance
        self.balance += net_pnl_dollars
        if self.balance > self.peak_balance:
            self.peak_balance = self.balance

        # Track
        self.trade_count += 1
        self.total_pnl += net_pnl_dollars
        self.total_fees += fee_pct / 100.0 * pos.notional

        if net_pnl_dollars >= 0:
            self.wins += 1
            self.consecutive_losses = 0
        else:
            self.losses += 1
            self.consecutive_losses += 1

        # Daily tracking
        self._reset_daily_if_new_day()
        self.daily_pnl += net_pnl_dollars

        # Update Kelly fraction
        if self.cfg.sizing == "kelly":
            self.trade_returns.append(net_pnl_pct / 100.0)
            if len(self.trade_returns) >= 10:
                arr = np.array(self.trade_returns[-100:])  # Lookback 100 trades
                mean_ret = float(np.mean(arr))
                var_ret = float(np.var(arr)) if len(arr) > 1 else 1e-6
                if var_ret > 0:
                    raw = mean_ret / var_ret
                    self.kelly_f = max(0.05, min(raw * 0.5, 0.5))

        # Equity curve snapshot
        self.equity_curve.append({
            "trade_id": pos.id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "balance": round(self.balance, 2),
            "pnl": round(net_pnl_dollars, 4),
            "pnl_pct": round(net_pnl_pct, 4),
        })

        # Build trade record
        trade = {
            "trade_id": pos.id,
            "direction": pos.direction,
            "entry_time": pos.entry_dt,
            "exit_time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
            "hold_seconds": round(hold_secs, 1),
            "entry_paxg": pos.entry_paxg,
            "entry_xaut": pos.entry_xaut,
            "entry_z": round(pos.entry_z, 4),
            "exit_paxg": paxg_px,
            "exit_xaut": xaut_px,
            "exit_z": round(z_score, 4),
            "notional": round(pos.notional, 2),
            "leverage": pos.leverage,
            "gross_pnl_pct": round(gross_pnl_pct, 4),
            "net_pnl_pct": round(net_pnl_pct, 4),
            "fee_pct": round(fee_pct, 4),
            "pnl_usd": round(net_pnl_dollars, 4),
            "balance_after": round(self.balance, 2),
            "exit_reason": reason,
            "mae_pct": round(pos.max_mae_pct, 4),
            "mfe_pct": round(pos.mfe_pct, 4),
        }

        # Log
        self.logger.log_trade(self.cfg.id, trade)

        self.position = None
        return trade

    def _reset_daily_if_new_day(self):
        """Reset daily P&L counter when UTC date changes."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self.current_day:
            self.daily_pnl = 0.0
            self.consecutive_losses = 0
            self.current_day = today

    def check_margin(self, paxg_px: float, xaut_px: float) -> Optional[str]:
        """Check if position is near liquidation. Returns reason if margin call."""
        if self.position is None or self.cfg.leverage <= 1.0:
            return None

        # Update MAE tracking
        pnl_pct = self.position.unrealized_pnl_pct(paxg_px, xaut_px, self.cfg.beta)
        if pnl_pct < self.position.max_mae_pct:
            self.position.max_mae_pct = pnl_pct
        if pnl_pct > self.position.mfe_pct:
            self.position.mfe_pct = pnl_pct

        # Margin check
        margin_required = self.position.notional / self.cfg.leverage
        if margin_required > 0:
            margin_ratio = self.balance / margin_required
            if margin_ratio < 1.05:
                return "MARGIN_CALL"

        # Ruin check
        unrealized_dollars = pnl_pct / 100.0 * self.position.notional
        if self.balance + unrealized_dollars <= 0:
            return "RUIN"

        return None

    def update_position_mae_mfe(self, paxg_px: float, xaut_px: float):
        """Track MAE/MFE on open position without margin call."""
        if self.position is None:
            return
        pnl_pct = self.position.unrealized_pnl_pct(paxg_px, xaut_px, self.cfg.beta)
        if pnl_pct < self.position.max_mae_pct:
            self.position.max_mae_pct = pnl_pct
        if pnl_pct > self.position.mfe_pct:
            self.position.mfe_pct = pnl_pct

    def to_summary(self) -> dict:
        return {
            "strategy_id": self.cfg.id,
            "balance": round(self.balance, 2),
            "pnl_total": round(self.total_pnl, 2),
            "pnl_total_pct": round((self.balance / self.initial_balance - 1) * 100, 2),
            "peak_balance": round(self.peak_balance, 2),
            "max_drawdown_pct": round(self.max_drawdown_pct, 2),
            "trades": self.trade_count,
            "wins": self.wins,
            "losses": self.losses,
            "win_rate": round(self.win_rate, 1),
            "consecutive_losses": self.consecutive_losses,
            "daily_pnl": round(self.daily_pnl, 2),
            "total_fees": round(self.total_fees, 2),
            "kelly_f": round(self.kelly_f, 4),
            "has_position": self.position is not None,
        }


# ══════════════════════════════════════════════════════════════════════════
#  SIGNAL ENGINE — State machine from backtester v2
# ══════════════════════════════════════════════════════════════════════════

class SignalEngine:
    """Full exit condition state machine, mirroring backtester v2."""

    def __init__(self, cfg: StrategyConfig):
        self.cfg = cfg
        self.dislocation_active: bool = False
        self.dislocation_start_time: float = 0.0

    def evaluate(self, z_score: float, now: float, in_position: bool,
                 hold_secs: float = 0.0) -> Optional[str]:
        """
        Evaluate entry/exit conditions. Returns:
          - None: no action
          - "SHORT_PAXG" or "LONG_PAXG": enter position
          - "TAKE_PROFIT", "STOP_LOSS", "TIME_STOP": exit position

        NOTE: REVERSION_OVERSHOOT is handled in StrategyRunner.tick() because
        it needs the actual position direction (which the SignalEngine doesn't store).
        """
        abs_z = abs(z_score)

        # ═══ POSITION MANAGEMENT (exit checks) ═══
        if in_position:
            # 1. Take profit: Z reverts to within exit zone.
            #    When exit_z=0.0, abs_z < 0 is never true, so TAKE_PROFIT won't fire.
            #    That's correct — the overshoot handler in tick() catches zero-crossings.
            if self.cfg.exit_z > 0 and abs_z < self.cfg.exit_z:
                return "TAKE_PROFIT"

            # 2. Time stop
            if hold_secs >= self.cfg.max_hold_min * 60:
                return "TIME_STOP"

            # 3. Stop-loss: Z exceeds threshold
            if abs_z > self.cfg.stop_loss_z:
                return "STOP_LOSS"

            return None

        # ═══ SIGNAL DETECTION (entry checks) ═══
        if not self.dislocation_active and abs_z >= self.cfg.entry_z:
            self.dislocation_active = True
            self.dislocation_start_time = now
            return None  # Just started watching

        elif self.dislocation_active:
            # Cancel on runaway: Z blew past stop-loss during confirmation hold.
            # Prevents entering a position that would be instantly stopped out.
            if abs_z > self.cfg.stop_loss_z:
                self.dislocation_active = False
                return None

            # Hysteresis: Z reverted below threshold
            if abs_z < self.cfg.hysteresis_z:
                self.dislocation_active = False
                return None

            # Confirmation hold elapsed
            elapsed = now - self.dislocation_start_time
            if elapsed >= self.cfg.hold_seconds:
                direction = self._direction_from_z(z_score)
                self.dislocation_active = False
                return direction

        return None

    def _direction_from_z(self, z_score: float) -> str:
        """PAXG rich → SHORT PAXG. PAXG cheap → LONG PAXG."""
        return "SHORT_PAXG" if z_score > 0 else "LONG_PAXG"

    def reset(self):
        self.dislocation_active = False
        self.dislocation_start_time = 0.0


# ══════════════════════════════════════════════════════════════════════════
#  RISK MANAGER — Kill switches
# ══════════════════════════════════════════════════════════════════════════

class RiskManager:
    """Evaluates risk guardrails per strategy."""

    def __init__(self, limits: RiskLimits):
        self.limits = limits

    def check(self, account: PaperAccount) -> Optional[str]:
        """
        Return reason string if any risk limit is breached, else None.
        """
        # Max drawdown
        if account.max_drawdown_pct > self.limits.max_drawdown_pct:
            return f"MAX_DRAWDOWN ({account.max_drawdown_pct:.1f}% > {self.limits.max_drawdown_pct:.0f}%)"

        # Daily loss
        daily_pnl_pct = (account.daily_pnl / account.initial_balance) * 100.0
        if daily_pnl_pct < -self.limits.daily_loss_pct:
            return f"DAILY_LOSS ({daily_pnl_pct:.1f}% < -{self.limits.daily_loss_pct:.0f}%)"

        # Consecutive losses
        if account.consecutive_losses >= self.limits.consecutive_loss_limit:
            return f"CONSECUTIVE_LOSSES ({account.consecutive_losses} >= {self.limits.consecutive_loss_limit})"

        return None


# ══════════════════════════════════════════════════════════════════════════
#  TRADE LOGGER — CSV + JSON per strategy
# ══════════════════════════════════════════════════════════════════════════

class TradeLogger:
    """File-based trade and state logging per strategy instance."""

    def __init__(self, log_dir: str):
        self.log_dir = log_dir
        os.makedirs(log_dir, exist_ok=True)
        self._csv_files: Dict[str, Any] = {}
        self._csv_writers: Dict[str, Any] = {}
        self._json_files: Dict[str, Any] = {}

    def _init_csv(self, strategy_id: str):
        if strategy_id in self._csv_files:
            return
        path = os.path.join(self.log_dir, f"paper_{strategy_id}.csv")
        f = open(path, "a", newline="")
        writer = csv.writer(f)
        writer.writerow([
            "trade_id", "direction", "entry_time", "exit_time", "hold_seconds",
            "entry_paxg", "entry_xaut", "entry_z",
            "exit_paxg", "exit_xaut", "exit_z",
            "notional", "leverage", "gross_pnl_pct", "net_pnl_pct",
            "fee_pct", "pnl_usd", "balance_after", "exit_reason",
            "mae_pct", "mfe_pct",
        ])
        self._csv_files[strategy_id] = f
        self._csv_writers[strategy_id] = writer

    def log_trade(self, strategy_id: str, trade: dict):
        self._init_csv(strategy_id)
        w = self._csv_writers[strategy_id]
        w.writerow([
            trade["trade_id"], trade["direction"],
            trade["entry_time"], trade["exit_time"], trade["hold_seconds"],
            trade["entry_paxg"], trade["entry_xaut"], trade["entry_z"],
            trade["exit_paxg"], trade["exit_xaut"], trade["exit_z"],
            trade["notional"], trade["leverage"],
            trade["gross_pnl_pct"], trade["net_pnl_pct"],
            trade["fee_pct"], trade["pnl_usd"], trade["balance_after"],
            trade["exit_reason"], trade["mae_pct"], trade["mfe_pct"],
        ])
        self._csv_files[strategy_id].flush()

    def save_summary(self, strategy_id: str, summary: dict):
        path = os.path.join(self.log_dir, f"paper_{strategy_id}_summary.json")
        with open(path, "w") as f:
            json.dump(summary, f, indent=2)

    def save_equity_curve(self, strategy_id: str, equity: List[dict]):
        path = os.path.join(self.log_dir, f"paper_{strategy_id}_equity.json")
        with open(path, "w") as f:
            json.dump(equity, f, indent=2)

    def save_state(self, strategy_id: str, state: dict):
        path = os.path.join(self.log_dir, f"paper_{strategy_id}_state.json")
        with open(path, "w") as f:
            json.dump(state, f, indent=2)

    def cleanup(self):
        for f in self._csv_files.values():
            try:
                f.close()
            except Exception:
                pass


# ══════════════════════════════════════════════════════════════════════════
#  STRATEGY RUNNER — Orchestrates one strategy instance
# ══════════════════════════════════════════════════════════════════════════

class StrategyRunner:
    """Runs the full lifecycle for one strategy instance."""

    def __init__(self, cfg: StrategyConfig, feed: PriceFeed, logger: TradeLogger):
        self.cfg = cfg
        self.feed = feed
        self.logger = logger
        self.spread = SpreadEngine(cfg)
        self.signal = SignalEngine(cfg)
        self.account = PaperAccount(cfg, logger)
        self.risk = RiskManager(cfg.risk)
        self.halted: bool = False
        self.halt_reason: str = ""
        self._status_timer: float = 0.0
        self._state_save_timer: float = 0.0
        self._warmup_printed: bool = False

    def tick(self, now: float) -> Optional[dict]:
        """
        Process one tick. Returns trade dict if a position was closed, else None.
        """
        if self.halted:
            return None

        paxg_px, xaut_px = self.feed.get_pair(
            self.cfg.paxg_exchange, self.cfg.paxg_ticker,
            self.cfg.xaut_exchange, self.cfg.xaut_ticker,
        )
        if paxg_px is None or xaut_px is None:
            return None

        # Compute spread & Z-score
        spread_val = self.spread.compute_spread(paxg_px, xaut_px)
        if spread_val is None:
            return None

        z_score = self.spread.update(spread_val, now)

        # Warmup
        if z_score is None:
            if not self._warmup_printed and now - self._status_timer >= 60:
                self._warmup_printed = True
                print(f"  🔄 [{self.cfg.id}] Warming up rolling window... "
                      f"({len(self.spread.spreads)}/{self.spread.spreads.maxlen} samples)")
            return None

        # Daily reset & risk guardrails (run every tick after warmup)
        self.account._reset_daily_if_new_day()
        risk_reason = self.risk.check(self.account)
        if risk_reason:
            self.halted = True
            self.halt_reason = risk_reason
            print(f"\n  🛑 [{self.cfg.id}] RISK HALT: {risk_reason}")
            return None

        # Position management
        if self.account.position is not None:
            hold_secs = now - self.account.position.entry_time

            # Margin check
            margin_reason = self.account.check_margin(paxg_px, xaut_px)
            if margin_reason:
                return self.account.close_position(paxg_px, xaut_px, z_score, margin_reason)

            # Update MAE/MFE
            self.account.update_position_mae_mfe(paxg_px, xaut_px)

            # Exit conditions (TAKE_PROFIT, TIME_STOP, STOP_LOSS)
            action = self.signal.evaluate(z_score, now, in_position=True,
                                          hold_secs=hold_secs)
            if action in ("TAKE_PROFIT", "STOP_LOSS", "TIME_STOP"):
                return self.account.close_position(paxg_px, xaut_px, z_score, action)

            # REVERSION_OVERSHOOT: Z crossed zero against the position direction.
            # This MUST use the actual position direction, not the current Z sign.
            # Minimum hold guard: prevent instant whipsaw from the same bar's
            # price noise (must hold at least one full bar interval before
            # zero-crossing exit can fire).
            min_hold_for_overshoot = max(self.cfg.hold_seconds, 60)
            if (self.account.position is not None
                    and hold_secs >= min_hold_for_overshoot):
                pos_dir = self.account.position.direction
                if pos_dir == "SHORT_PAXG" and z_score < -self.cfg.exit_z:
                    return self.account.close_position(paxg_px, xaut_px, z_score,
                                                       "REVERSION_OVERSHOOT")
                elif pos_dir == "LONG_PAXG" and z_score > self.cfg.exit_z:
                    return self.account.close_position(paxg_px, xaut_px, z_score,
                                                       "REVERSION_OVERSHOOT")

            return None

        # Signal detection (entry)
        action = self.signal.evaluate(z_score, now, in_position=False)
        if action in ("SHORT_PAXG", "LONG_PAXG"):
            if abs(z_score) > self.cfg.stop_loss_z:
                return None
            self.account.open_position(action, paxg_px, xaut_px, z_score)
            self._print_entry(action, paxg_px, xaut_px, z_score)

        return None

    def periodic_status(self, now: float, interval: float = 60.0):
        """Print periodic status line."""
        if now - self._status_timer < interval:
            return

        self._status_timer = now
        paxg_px, xaut_px = self.feed.get_pair(
            self.cfg.paxg_exchange, self.cfg.paxg_ticker,
            self.cfg.xaut_exchange, self.cfg.xaut_ticker,
        )
        if paxg_px is None or xaut_px is None:
            return

        spread_val = self.spread.compute_spread(paxg_px, xaut_px)
        if spread_val is None:
            return

        # Use cached Z from SpreadEngine for consistency with tick() decisions.
        # (Don't recompute from current prices — that would show a different Z
        # than what the strategy is actually acting on.)
        z = self.spread._cached_z if self.spread._cached_z is not None else 0.0

        pos_str = ""
        if self.account.position is not None:
            pos = self.account.position
            upnl = pos.unrealized_pnl_pct(paxg_px, xaut_px, self.cfg.beta)
            pos_str = f"  [POS: {pos.direction} | uPnL: {upnl:+.3f}%]"

        halt_str = f"  ⛔ HALTED: {self.halt_reason}" if self.halted else ""
        daily_str = f"  Day PnL: ${self.account.daily_pnl:+.0f}"
        color = "\033[92m" if z > 0 else "\033[91m"
        rst = "\033[0m"

        print(f"[{self.cfg.id}] "
              f"Z:{color}{z:+.2f}{rst} | "
              f"Bal:${self.account.balance:,.0f} | "
              f"Trades:{self.account.trade_count} | "
              f"WR:{self.account.win_rate:.0f}% | "
              f"DD:{self.account.max_drawdown_pct:.1f}%"
              f"{daily_str}{pos_str}{halt_str}")

    def save_periodic_state(self, now: float, interval: float = 300.0):
        """Save state JSON every 5 minutes for crash recovery."""
        if now - self._state_save_timer < interval:
            return
        self._state_save_timer = now
        state = {
            "strategy_id": self.cfg.id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "halted": self.halted,
            "halt_reason": self.halt_reason,
            "balance": self.account.balance,
            "peak_balance": self.account.peak_balance,
            "trades": self.account.trade_count,
            "wins": self.account.wins,
            "losses": self.account.losses,
            "kelly_f": self.account.kelly_f,
            "window_samples": len(self.spread.spreads),
        }
        self.logger.save_state(self.cfg.id, state)

    def _print_entry(self, direction: str, paxg_px: float, xaut_px: float,
                     z_score: float):
        pos = self.account.position
        if pos is None:
            return
        bar = "═" * 60
        print(f"\n{bar}")
        print(f"  📈 [{self.cfg.id}] TRADE #{pos.id} OPENED")
        print(f"  Direction  : {direction}")
        print(f"  PAXG       : {paxg_px:.2f} ({self.cfg.paxg_exchange})")
        print(f"  XAUT       : {xaut_px:.2f} ({self.cfg.xaut_exchange})")
        print(f"  Z-Score    : {z_score:+.3f}")
        print(f"  Notional   : ${pos.notional:,.0f} @ {self.cfg.leverage:.0f}x")
        print(f"  Balance    : ${self.account.balance:,.0f}")
        print(f"{bar}")

    def _print_exit(self, reason: str, pnl: float, pnl_pct: float, hold: float,
                    z_score: float):
        color = "\033[92m" if pnl > 0 else "\033[91m"
        rst = "\033[0m"
        bar = "─" * 60
        print(f"{bar}")
        print(f"  📉 [{self.cfg.id}] TRADE CLOSED ({reason}) "
              f"PnL: {color}${pnl:+.2f} ({pnl_pct:+.2f}%){rst}")
        print(f"  Hold: {hold:.0f}s | Exit Z: {z_score:+.3f} | "
              f"Bal: ${self.account.balance:,.0f}")
        print(f"{bar}")

    def finalize(self):
        """Save final state on shutdown."""
        self.logger.save_summary(self.cfg.id, self.account.to_summary())
        self.logger.save_equity_curve(self.cfg.id, self.account.equity_curve)
        summary = self.account.to_summary()
        short_id = self.cfg.id
        print(f"\n  ✅ [{short_id}] Final — "
              f"Bal: ${summary['balance']:,.0f} | "
              f"Trades: {summary['trades']} | "
              f"WR: {summary['win_rate']}% | "
              f"Max DD: {summary['max_drawdown_pct']}% | "
              f"Fees: ${summary['total_fees']:,.0f}")


# ══════════════════════════════════════════════════════════════════════════
#  ENGINE — Orchestrator
# ══════════════════════════════════════════════════════════════════════════

class Engine:
    """Top-level engine that manages WebSocket feeds and strategy runners."""

    def __init__(self, config: EngineConfig):
        self.config = config
        self.feed = PriceFeed()
        self.logger = TradeLogger(config.log_dir)
        self.runners: List[StrategyRunner] = []
        self._running = True

    async def run(self):
        print("╔══════════════════════════════════════════════════════╗")
        print("║       SpreadBot Phase 4 — Paper Trading Engine       ║")
        print("╚══════════════════════════════════════════════════════╝")
        print(f"\n📋 Loading {len(self.config.strategies)} strategies...")

        # ── Build WebSocket feeds ────────────────────────────────────
        aster_tickers: set = set()
        dydx_tickers: set = set()

        for cfg in self.config.strategies:
            if not cfg.enabled:
                continue
            if cfg.paxg_exchange == "aster":
                aster_tickers.add(cfg.paxg_ticker)
            elif cfg.paxg_exchange == "dydx":
                dydx_tickers.add(cfg.paxg_ticker)
            if cfg.xaut_exchange == "aster":
                aster_tickers.add(cfg.xaut_ticker)
            elif cfg.xaut_exchange == "dydx":
                dydx_tickers.add(cfg.xaut_ticker)

        tasks = []

        if aster_tickers:
            aster_feed = AsterFeed(self.feed)
            for tk in aster_tickers:
                aster_feed.add_ticker(tk, use_mark_price=True)
            tasks.append(asyncio.create_task(aster_feed.run()))
            # Also start REST polling for Aster tickers as fallback
            # (PAXGUSDT has no live bookTicker stream on Aster)
            aster_rest = AsterRestPoller(self.feed, list(aster_tickers), interval=5.0)
            tasks.append(asyncio.create_task(aster_rest.run()))

        if dydx_tickers:
            dydx_feed = DydxFeed(self.feed)
            for tk in dydx_tickers:
                dydx_feed.add_ticker(tk)
            tasks.append(asyncio.create_task(dydx_feed.run()))

        # ── Build strategy runners ───────────────────────────────────
        for cfg in self.config.strategies:
            if not cfg.enabled:
                continue
            runner = StrategyRunner(cfg, self.feed, self.logger)
            self.runners.append(runner)
            print(f"  📐 [{cfg.id}] {cfg.paxg_exchange}:{cfg.paxg_ticker} × "
                  f"{cfg.xaut_exchange}:{cfg.xaut_ticker} | "
                  f"{cfg.leverage:.0f}x | {cfg.sizing} | "
                  f"EZ={cfg.entry_z} XZ={cfg.exit_z} SL={cfg.stop_loss_z}")

        # Seed historical window (optional — load from saved data)
        self._seed_from_backtest_data()

        print(f"\n🚀 Engine starting. {len(tasks)} WebSocket feed(s), "
              f"{len(self.runners)} strategy(s). Press Ctrl+C to stop.\n")

        # ── Main loop ────────────────────────────────────────────────
        start_time = time.time()
        tick = 0

        while self._running:
            now = time.time()

            # Run each strategy's tick
            for runner in self.runners:
                try:
                    trade = runner.tick(now)
                    if trade:
                        runner._print_exit(
                            trade["exit_reason"], trade["pnl_usd"],
                            trade["net_pnl_pct"], trade["hold_seconds"],
                            trade["exit_z"],
                        )
                    runner.periodic_status(now, self.config.status_interval_sec)
                    runner.save_periodic_state(now, 300)
                except Exception as e:
                    print(f"  ❌ [{runner.cfg.id}] Error: {e}")
                    traceback.print_exc()

            tick += 1
            await asyncio.sleep(0.1)  # 100ms loop — responsive but not CPU-hungry

        # ── Shutdown ─────────────────────────────────────────────────
        print("\n🛑 Shutting down...")
        for runner in self.runners:
            runner.finalize()
        self.logger.cleanup()

        elapsed = time.time() - start_time
        print(f"\n⏱  Engine ran for {elapsed:.0f}s ({elapsed/3600:.1f}h)")

    def _seed_from_backtest_data(self):
        """Recalibrate cointegration and seed rolling window from accumulated historical data.
        
        This replaces the old approach of just seeding the last N minutes of spread data.
        Instead it:
        1. Loads ALL accumulated 1m CSV data for both legs
        2. Re-fits the OLS cointegration (beta, alpha) from full history
        3. Computes the full spread series and rolling Z-score
        4. Seeds the deque with exactly rolling_window_min samples
        5. Pre-computes _cached_z so the first tick has a valid, calibrated Z-score
        """
        import pandas as pd
        import numpy as np
        import glob as _glob

        for runner in self.runners:
            try:
                state_path = os.path.join(
                    self.config.log_dir,
                    f"paper_{runner.cfg.id}_state.json"
                )
                label = "resuming" if os.path.exists(state_path) else "fresh start"
                print(f"  📐 [{runner.cfg.id}] Recalibrating cointegration ({label})")

                paxg_files = sorted(_glob.glob(
                    f"data/{runner.cfg.paxg_exchange.capitalize()}_PAXG_1m_*.csv"
                ))
                xaut_files = sorted(_glob.glob(
                    f"data/{runner.cfg.xaut_exchange.capitalize()}_XAUT_1m_*.csv"
                ))

                if not paxg_files or not xaut_files:
                    print(f"  ⚠️  [{runner.cfg.id}] No historical CSV data — cannot calibrate (will use config beta/alpha)")
                    continue

                # Load all accumulated data
                paxg_parts = [pd.read_csv(f, index_col='datetime') for f in paxg_files]
                xaut_parts = [pd.read_csv(f, index_col='datetime') for f in xaut_files]
                paxg_df = pd.concat(paxg_parts).sort_index()
                xaut_df = pd.concat(xaut_parts).sort_index()

                # Align on common timestamps
                common_idx = paxg_df.index.intersection(xaut_df.index)
                if len(common_idx) < 120:
                    print(f"  ⚠️  [{runner.cfg.id}] Only {len(common_idx)} common rows — need ≥120 for calibration")
                    continue

                paxg_close = paxg_df.loc[common_idx, 'close'].astype(float)
                xaut_close = xaut_df.loc[common_idx, 'close'].astype(float)

                # --- OLS: log(PAXG) = alpha + beta * log(XAUT) ---
                log_paxg = np.log(paxg_close.values)
                log_xaut = np.log(xaut_close.values)
                # OLS closed-form: beta = cov(log_x, log_p) / var(log_x)
                x_mean = log_xaut.mean()
                p_mean = log_paxg.mean()
                beta_num = np.sum((log_xaut - x_mean) * (log_paxg - p_mean))
                beta_den = np.sum((log_xaut - x_mean) ** 2)
                beta = beta_num / beta_den
                alpha = p_mean - beta * x_mean

                # Override runner config with calibrated values
                runner.cfg.beta = float(beta)
                runner.cfg.alpha = float(alpha)
                print(f"  📐 [{runner.cfg.id}] OLS fitted: β={beta:.4f}, α={alpha:.4f}  (from {len(common_idx)} rows)")

                # --- Compute full spread series ---
                spread_series = log_paxg - beta * log_xaut - alpha

                # --- Seed the deque with the tail (rolling_window_min samples) ---
                window_mins = runner.cfg.rolling_window_min
                tail = spread_series[-window_mins:]
                runner.spread.spreads.clear()
                for s in tail:
                    runner.spread.spreads.append(float(s))

                if len(runner.spread.spreads) > 0:
                    runner.spread._last_added_spread = runner.spread.spreads[-1]

                # --- Pre-compute Z-score from the seeded window ---
                arr = np.array(runner.spread.spreads)
                mean = float(np.mean(arr))
                std = float(np.std(arr))
                if std > 0 and len(arr) >= 10:
                    runner.spread._cached_z = (runner.spread._last_added_spread - mean) / std
                    print(f"  📐 [{runner.cfg.id}] Seeded {len(arr)} spreads, "
                          f"Z={runner.spread._cached_z:+.3f} (mean={mean:.6f}, std={std:.6f})")
                else:
                    runner.spread._cached_z = None
                    print(f"  ⚠️  [{runner.cfg.id}] Cannot compute initial Z (std=0 or <10 samples)")

            except Exception as e:
                print(f"  ⚠️  [{runner.cfg.id}] Calibration failed: {e} (will use config beta/alpha)")

    def stop(self):
        self._running = False


# ══════════════════════════════════════════════════════════════════════════
#  CLI & DEFAULT CONFIG GENERATION
# ══════════════════════════════════════════════════════════════════════════

def generate_default_config() -> EngineConfig:
    """Generate the recommended Phase 4 config based on backtest/MC results."""

    # Risk params from MC/backtest data:
    # Aster/Aster: zero ruin up to 100x, max DD at 10x is ~5%. Conservative: 20% DD, 5% daily
    # dYdX/Aster: ruins at 100x, max DD at 10x ~50%. Wider limits: 30% DD, 10% daily
    # Optimal: EZ=0.5, XZ=0.0, MH=240, SL=5.0

    strategies = []

    # ── Aster/Aster strategies ──
    for lev, sizing in [(1.0, "fixed"), (5.0, "kelly"), (10.0, "kelly")]:
        risk = RiskLimits(
            max_drawdown_pct=20.0 if lev <= 5 else 30.0,
            daily_loss_pct=5.0 if lev <= 5 else 10.0,
            consecutive_loss_limit=15 if lev <= 5 else 10,
            max_leverage=lev,
        )
        strategies.append(StrategyConfig(
            id=f"aster_aster_{int(lev)}x_{sizing}",
            paxg_exchange="aster", xaut_exchange="aster",
            paxg_ticker="PAXGUSDT", xaut_ticker="XAUUSDT",
            entry_z=0.5, exit_z=0.0, max_hold_min=240,
            stop_loss_z=5.0, hysteresis_z=0.3, hold_seconds=15,
            rolling_window_min=120,
            leverage=lev, sizing=sizing,
            position_value=1000.0, fees_bps=5.0,
            initial_balance=10000.0,
            risk=risk,
            beta=1.0, alpha=0.0,  # Will be auto-detected from backtest data
        ))

    # ── dYdX/Aster strategies ──
    for lev, sizing in [(1.0, "fixed"), (5.0, "kelly")]:
        risk = RiskLimits(
            max_drawdown_pct=30.0,
            daily_loss_pct=10.0,
            consecutive_loss_limit=10,
            max_leverage=lev,
        )
        strategies.append(StrategyConfig(
            id=f"dydx_aster_{int(lev)}x_{sizing}",
            paxg_exchange="dydx", xaut_exchange="aster",
            paxg_ticker="PAXG-USD", xaut_ticker="XAUUSDT",
            entry_z=0.5, exit_z=0.0, max_hold_min=240,
            stop_loss_z=5.0, hysteresis_z=0.3, hold_seconds=15,
            rolling_window_min=120,
            leverage=lev, sizing=sizing,
            position_value=1000.0, fees_bps=5.0,
            initial_balance=10000.0,
            risk=risk,
            beta=1.0, alpha=0.0,
        ))

    return EngineConfig(
        strategies=strategies,
        log_dir="logs",
        status_interval_sec=60,
    )


def generate_single_config(args) -> EngineConfig:
    """Generate a single-strategy config from CLI args."""
    risk = RiskLimits(
        max_drawdown_pct=args.max_dd if hasattr(args, 'max_dd') else 20.0,
        daily_loss_pct=args.daily_loss if hasattr(args, 'daily_loss') else 5.0,
        consecutive_loss_limit=args.max_consecutive_loss if hasattr(args, 'max_consecutive_loss') else 10,
    )
    pair_tag = f"{args.paxg_exchange}_{args.xaut_exchange}"
    strategy = StrategyConfig(
        id=f"{pair_tag}_{int(args.leverage)}x_{args.sizing}",
        paxg_exchange=args.paxg_exchange,
        xaut_exchange=args.xaut_exchange,
        paxg_ticker=args.paxg_ticker,
        xaut_ticker=args.xaut_ticker,
        entry_z=args.entry_z,
        exit_z=args.exit_z,
        max_hold_min=args.max_hold,
        stop_loss_z=args.stop_loss_z,
        hysteresis_z=args.hysteresis_z if hasattr(args, 'hysteresis_z') else args.entry_z - 0.2,
        hold_seconds=args.hold_seconds if hasattr(args, 'hold_seconds') else 15,
        rolling_window_min=args.rolling_window if hasattr(args, 'rolling_window') else 120,
        leverage=args.leverage,
        sizing=args.sizing,
        position_value=args.position_value,
        fees_bps=args.fees_bps,
        initial_balance=args.initial_balance,
        risk=risk,
        beta=args.beta if hasattr(args, 'beta') else 1.0,
        alpha=args.alpha if hasattr(args, 'alpha') else 0.0,
    )
    return EngineConfig(strategies=[strategy])


# ══════════════════════════════════════════════════════════════════════════
#  MAIN ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="SpreadBot Phase 4 — Paper Trading Engine"
    )
    parser.add_argument("--config", type=str, default=None,
                        help="Path to engine config JSON (multi-strategy mode)")

    # Single-strategy inline args
    parser.add_argument("--paxg-exchange", default="aster",
                        choices=["aster", "dydx"])
    parser.add_argument("--xaut-exchange", default="aster",
                        choices=["aster", "dydx"])
    parser.add_argument("--paxg-ticker", default="PAXGUSDT")
    parser.add_argument("--xaut-ticker", default="XAUUSDT")
    parser.add_argument("--entry-z", type=float, default=0.5)
    parser.add_argument("--exit-z", type=float, default=0.0)
    parser.add_argument("--max-hold", type=int, default=240)
    parser.add_argument("--stop-loss-z", type=float, default=5.0)
    parser.add_argument("--hysteresis-z", type=float, default=0.3)
    parser.add_argument("--hold-seconds", type=int, default=15)
    parser.add_argument("--rolling-window", type=int, default=120)
    parser.add_argument("--leverage", type=float, default=1.0)
    parser.add_argument("--sizing", default="fixed",
                        choices=["fixed", "kelly", "compound"])
    parser.add_argument("--position-value", type=float, default=1000.0)
    parser.add_argument("--fees-bps", type=float, default=5.0)
    parser.add_argument("--initial-balance", type=float, default=10000.0)
    parser.add_argument("--beta", type=float, default=1.0)
    parser.add_argument("--alpha", type=float, default=0.0)
    parser.add_argument("--max-dd", type=float, default=20.0)
    parser.add_argument("--daily-loss", type=float, default=5.0)
    parser.add_argument("--max-consecutive-loss", type=int, default=10)
    parser.add_argument("--generate-config", action="store_true",
                        help="Generate default engine_config.json and exit")

    args = parser.parse_args()

    # Generate config mode
    if args.generate_config:
        cfg = generate_default_config()
        path = "engine_config.json"
        cfg.save(path)
        print(f"✅ Default config saved to {path}")
        print(f"   Strategies: {len(cfg.strategies)}")
        for s in cfg.strategies:
            print(f"     [{s.id}] {s.paxg_exchange}:{s.paxg_ticker} × "
                  f"{s.xaut_exchange}:{s.xaut_ticker} | "
                  f"{s.leverage:.0f}x | {s.sizing}")
        return

    # Load config
    if args.config:
        print(f"Loading config from {args.config}...")
        config = EngineConfig.from_file(args.config)
    else:
        print("No --config specified. Using single-strategy inline mode.")
        config = generate_single_config(args)

    if not config.strategies:
        print("ERROR: No strategies defined. Use --generate-config or --config.")
        sys.exit(1)

    # Run engine
    engine = Engine(config)

    # Graceful shutdown handling
    def _shutdown(sig=None, frame=None):
        print("\n\n🛑 Received interrupt signal...")
        engine.stop()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        asyncio.run(engine.run())
    except KeyboardInterrupt:
        pass
    finally:
        engine.logger.cleanup()


if __name__ == "__main__":
    main()
