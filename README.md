# SpreadBot: Cross-Exchange Cointegration Arbitrage

SpreadBot is a statistical arbitrage system designed to detect and exploit cointegration discrepancies between gold-pegged tokens (**PAXG** and **XAUT**) across multiple exchanges, specifically **Hyperliquid**, **Aster**, and **dYdX**.

## Overview

The bot identifies "dislocations" in the price spread between PAXG and XAUT. When the spread deviates significantly from its historical mean (measured by Z-score), the bot enters a mean-reversion trade:
- **Short the rich leg** (the asset that is relatively overvalued).
- **Long the cheap leg** (the asset that is relatively undervalued).

Once the spread reverts to its mean, the positions are closed for a profit.

---

## Suite of Tools & Scripts

### Core Cointegration & Analysis
- **`data_fetcher.py`**: Fetches historical 1-minute OHLCV candles from Hyperliquid, Aster, and dYdX.
- **`analyzer.py` / `analyzer_multi.py`**: Performs Engle-Granger cointegration testing, OLS regression to find hedge ratio ($\beta$) and intercept ($\alpha$), and ADF tests.
- **`backtester.py`**: A vectorized grid-search backtester to evaluate entry/exit Z-scores, maximum hold times, stop losses, and fee structures.

### Simulations & Modeling
- **`ou_simulator.py`**: Simulates spreads using the Ornstein-Uhlenbeck process to study mean reversion and half-life behaviors.
- **`profit_surface.py`**: Generates 3D parameter optimization plots representing Sharpe Ratio or net returns across entry/exit Z-score grids.
- **`mc_plots.py`**: Runs Monte Carlo simulations of the trading strategy to forecast equity distributions, ruin probabilities, and drawdowns.

### Real-Time & Utilities
- **`tick_logger.py`**: Connects to WebSockets (e.g. Aster, dYdX) to stream and log real-time tick data for subsequent microstructural analysis.
- **`equity_plots.py`**: Visualizes backtest performance, drawdown charts, and equity curves.

---

## Real-Time Paper Trading Engine (Phase 4)

Located in **`cointegration/paper_engine.py`**, this is a production-grade, multi-strategy, real-time paper trading engine supporting:
- **WebSockets Feed**: Streaming prices from Aster & dYdX with automatic REST API polling fallback for low-liquidity pairs.
- **State Machine**: Full exit condition execution (take profit, stop loss, time stop, reversion overshoot) matching the backtester.
- **Margin & Leverage**: Margin ratio tracking per strategy, automatic margin calls, and ruin halts.
- **Sizing Modes**: Fixed size, Compound, or Kelly/Half-Kelly sizing based on historical win/loss variances.
- **Risk Guardrails**: Automated halts on Max Drawdown, Daily Loss Limits, and Consecutive Losses.
- **Persistence**: Graceful shutdown saves states and reloads them on restart.

### Launching the Paper Engine

To run with a config file:
```bash
python cointegration/paper_engine.py --config engine_config.json
```

Or with inline arguments (single strategy):
```bash
python cointegration/paper_engine.py \
    --paxg-exchange aster \
    --xaut-exchange aster \
    --leverage 3.0 \
    --sizing kelly \
    --entry-z 0.5 \
    --exit-z 0.0
```

---

## Setup and Usage

1. **Environment Setup**:
   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install pandas statsmodels requests matplotlib websockets numpy
   ```

2. **Run Cointegration Analysis**:
   ```bash
   python cointegration/data_fetcher.py --days 30
   python cointegration/analyzer_multi.py
   python cointegration/backtester.py
   ```

---
*Disclaimer: This is an experimental trading project. Past paper performance does not guarantee real-world results.*
