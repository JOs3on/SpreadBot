# SpreadBot: Cross-Exchange Cointegration Arbitrage

SpreadBot is a statistical arbitrage system designed to detect and exploit cointegration discrepancies between gold-pegged tokens (**PAXG** and **XAUT**) across multiple exchanges, specifically **Hyperliquid** and **Aster**.

## Overview

The bot identifies "dislocations" in the price spread between PAXG and XAUT. When the spread deviates significantly from its historical mean (measured by Z-score), the bot enters a mean-reversion trade:
- **Short the rich leg** (the asset that is relatively overvalued).
- **Long the cheap leg** (the asset that is relatively undervalued).

Once the spread reverts to its mean, the positions are closed for a profit.

## Key Features

- **Multi-Exchange Data Fetching**: Pulls historical 1-minute OHLCV candles from Hyperliquid, Aster, and dYdX to analyze cointegration.
- **Offline Cointegration Analysis**: 
    - Uses OLS regression to find the hedge ratio ($\beta$) and intercept ($\alpha$).
    - Performs Augmented Dickey-Fuller (ADF) tests to confirm the spread is stationary.
- **Ornstein-Uhlenbeck (OU) Optimization**:
    - Calculates the mathematical **half-life of mean reversion** and uses it to set optimal time-based stop-losses.
- **Vectorized Backtesting**:
    - Runs grid-search simulations over multiple parameter sets (Entry Z, Exit Z, Max Hold Time) to find the highest Sharpe Ratio.
- **Real-Time Spread Monitoring (V2)**:
    - Connects simultaneously to **Hyperliquid (PAXG)** and **Aster (XAUT)** via WebSockets.
    - Maintains a **dynamic 120-minute rolling Z-score window** for agile real-time signal detection.
- **Paper Trading Engine**:
    - Simulates trade execution and logs PnL to CSV for strategy validation before risking real capital.

## Completed Milestones

- [x] **Milestone 1**: 1-minute historical data fetching and Engle-Granger cointegration testing.
- [x] **Milestone 2**: Real-time spread construction via Hyperliquid WebSockets.
- [x] **Milestone 3a**: Basic paper trading system with static parameters.
- [x] **Milestone 3b**: Strategy optimization (OU Half-life, Grid search) and V2 Dual-Exchange Paper Trader.

## Next Steps (Milestone 4)

- **Actual Trade Execution**: Integrate the Hyperliquid SDK to execute real market orders.
- **Secure Key Management**: Implement `.env` loader for API/Wallet credentials.
- **Live Performance Tracking**: Monitor execution slippage and funding rate impacts.

## Setup and Usage

1. **Environment**:
   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install pandas statsmodels requests matplotlib websockets numpy
   ```

2. **Run Analysis**:
   ```bash
   python cointegration/data_fetcher.py # Fetch 24h data
   python cointegration/analyzer_multi.py # Test across exchanges
   python cointegration/backtester.py # Find optimal params
   ```

3. **Launch Paper Trader**:
   ```bash
   python cointegration/paper_trader.py
   ```

---
*Note: This is an experimental trading project. Past performance in paper trading does not guarantee real-world results.*
