"""
SpreadBot Backtester v2 — Enhanced with fees, leverage, stop-loss, and Kelly sizing.

Features:
  --fees-bps         Round-trip taker fee in basis points (default: 5 for Aster)
  --leverage         Leverage multiplier (default: 1.0 = spot)
  --stop-loss-z      Force-close when |Z| exceeds this (added to grid search)
  --position-size    fixed | kelly (default: fixed)
  --position-value   Dollar notional per trade (default: 1000)
  --fast             Use reduced grid for quick iteration

Tracks per trade: MAE (max adverse excursion), MFE (max favorable excursion),
equity curve, max drawdown.
"""

import pandas as pd
import numpy as np
import statsmodels.api as sm
from statsmodels.tsa.stattools import adfuller
import itertools
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import time
import argparse
import glob
import os
import json
from datetime import datetime
import warnings
warnings.filterwarnings("ignore")


# ── OU Half-Life ────────────────────────────────────────────────────────────

def calculate_half_life(spread_series):
    """Fit OU process: dy = theta*(mu - y)*dt + sigma*dW. Half-life = ln(2)/theta."""
    y_prev = spread_series.shift(1).dropna()
    delta_y = spread_series.diff().dropna()
    y_prev, delta_y = y_prev.align(delta_y, join='inner')

    X = sm.add_constant(y_prev)
    model = sm.OLS(delta_y, X).fit()
    b = model.params.iloc[1]

    if b >= 0:
        return float('inf')
    return -np.log(2) / b


# ── Strategy Simulator v2 ──────────────────────────────────────────────────

def simulate_strategy(data, entry_z, exit_z, max_hold_min, stop_loss_z,
                      hysteresis_z, beta, leverage, fees_bps, position_size_mode,
                      position_value):
    """
    State-machine simulation of the spread strategy with full risk modeling.

    Returns:
        trades: list of trade dicts with MAE/MFE, fees, net PnL
        equity_curve: list of equity values at each step
    """
    prices_paxg = data['PAXG'].values
    prices_xaut = data['XAUT'].values
    z_scores = data['z_score'].values

    dislocation_active = False
    dislocation_start_idx = 0

    position = None
    trades = []

    # Equity tracking
    equity = position_value
    equity_curve = [equity]
    kelly_f = 0.25  # initial Kelly fraction, updated after trades accumulate

    for i in range(len(data)):
        z = z_scores[i]

        if np.isnan(z):
            equity_curve.append(equity)
            continue

        abs_z = abs(z)
        paxg_px = prices_paxg[i]
        xaut_px = prices_xaut[i]

        # ── Position Management ──────────────────────────────────────────
        if position is not None:
            hold_time_mins = i - position['entry_idx']

            # Calculate current gross PnL (unrealized)
            if position['direction'] == 'SHORT_PAXG':
                ret_paxg = (position['entry_paxg'] - paxg_px) / position['entry_paxg']
                ret_xaut = (xaut_px - position['entry_xaut']) / position['entry_xaut']
            else:
                ret_paxg = (paxg_px - position['entry_paxg']) / position['entry_paxg']
                ret_xaut = (position['entry_xaut'] - xaut_px) / position['entry_xaut']

            combined_ret = (ret_paxg + beta * ret_xaut) / (1 + beta) * leverage
            gross_pnl_pct = combined_ret * 100

            # Track MAE/MFE
            if gross_pnl_pct < position['mae_pct']:
                position['mae_pct'] = gross_pnl_pct
            if gross_pnl_pct > position['mfe_pct']:
                position['mfe_pct'] = gross_pnl_pct

            # Check exit conditions
            close_reason = None
            if abs_z < exit_z:
                close_reason = "TAKE_PROFIT"
            elif hold_time_mins >= max_hold_min:
                close_reason = "TIME_STOP"
            elif abs_z > stop_loss_z:
                close_reason = "STOP_LOSS"
            elif position['direction'] == 'SHORT_PAXG' and z < -exit_z:
                close_reason = "REVERSION_OVERSHOOT"
            elif position['direction'] == 'LONG_PAXG' and z > exit_z:
                close_reason = "REVERSION_OVERSHOOT"

            # Margin call check (if leveraged)
            if leverage > 1.0 and equity > 0:
                margin_required = position['position_size'] / leverage
                if margin_required > 0:
                    margin_ratio = equity / margin_required
                    if margin_ratio < 1.05:  # 5% buffer above maintenance
                        close_reason = "MARGIN_CALL"
            elif leverage > 1.0 and equity <= 0:
                close_reason = "RUIN"

            if close_reason:
                # Final PnL at close
                fee_pct = fees_bps / 100.0  # 5 bps = 0.05% of notional
                net_pnl_pct = gross_pnl_pct - fee_pct  # fee as % of position

                trades.append({
                    'entry_idx': position['entry_idx'],
                    'exit_idx': i,
                    'direction': position['direction'],
                    'hold_mins': int(hold_time_mins),
                    'gross_pnl_pct': round(gross_pnl_pct, 6),
                    'net_pnl_pct': round(net_pnl_pct, 6),
                    'fee_pct': round(fee_pct, 6),
                    'reason': close_reason,
                    'entry_z': round(position['entry_z'], 2),
                    'exit_z': round(z, 2),
                    'mae_pct': round(position['mae_pct'], 6),
                    'mfe_pct': round(position['mfe_pct'], 6),
                    'position_size': round(position['position_size'], 2),
                    'leverage': leverage,
                    'entry_paxg': position['entry_paxg'],
                    'exit_paxg': paxg_px,
                    'entry_xaut': position['entry_xaut'],
                    'exit_xaut': xaut_px,
                })

                # Update equity (clamp at 0 for ruin)
                pnl_dollars = net_pnl_pct / 100.0 * position['position_size']
                if close_reason == "RUIN":
                    equity = 0.0
                else:
                    equity += pnl_dollars

                position = None
                dislocation_active = False

                # Update Kelly fraction from all trades so far (half-Kelly with cap)
                if position_size_mode == "kelly" and len(trades) >= 10:
                    net_pnls = np.array([t['net_pnl_pct'] for t in trades]) / 100.0
                    mean_ret = np.mean(net_pnls)
                    var_ret = np.var(net_pnls) if len(net_pnls) > 1 else 1e-6
                    if var_ret > 0:
                        raw_kelly = mean_ret / var_ret
                        kelly_f = max(0.05, min(raw_kelly * 0.5, 0.5))  # half-Kelly, capped

            equity_curve.append(equity)
            continue

        # ── Signal Detection ─────────────────────────────────────────────
        if not dislocation_active and abs_z >= entry_z:
            dislocation_active = True
            dislocation_start_idx = i

        elif dislocation_active:
            if abs_z < hysteresis_z:
                dislocation_active = False
            else:
                elapsed_mins = i - dislocation_start_idx
                if elapsed_mins >= 1:
                    # Determine position size
                    if position_size_mode == "kelly":
                        size = max(kelly_f * equity, position_value * 0.1)  # min 10% of base
                    else:  # fixed
                        size = position_value

                    direction = 'SHORT_PAXG' if z > 0 else 'LONG_PAXG'

                    position = {
                        'entry_idx': i,
                        'direction': direction,
                        'entry_paxg': paxg_px,
                        'entry_xaut': xaut_px,
                        'entry_z': z,
                        'mae_pct': 0.0,
                        'mfe_pct': 0.0,
                        'position_size': size,
                    }
                    dislocation_active = False

        equity_curve.append(equity)

    return trades, equity_curve


# ── Parameter Evaluator ────────────────────────────────────────────────────

def evaluate_params(args):
    """Evaluate a single parameter combination. Called by ProcessPoolExecutor."""
    (data, entry_z, exit_z, max_hold_min, stop_loss_z, hysteresis_z,
     beta, leverage, fees_bps, position_size_mode, position_value) = args

    trades, equity_curve = simulate_strategy(
        data, entry_z, exit_z, max_hold_min, stop_loss_z,
        hysteresis_z, beta, leverage, fees_bps, position_size_mode,
        position_value
    )

    if not trades:
        return {
            'entry_z': entry_z, 'exit_z': exit_z,
            'max_hold_min': max_hold_min, 'stop_loss_z': stop_loss_z,
            'total_trades': 0, 'win_rate': 0.0, 'total_pnl_pct': 0.0,
            'sharpe': 0.0, 'max_drawdown_pct': 0.0,
            'avg_mae_pct': 0.0, 'avg_mfe_pct': 0.0,
            'stop_loss_count': 0, 'margin_call_count': 0,
        }

    df_trades = pd.DataFrame(trades)

    wins = len(df_trades[df_trades['net_pnl_pct'] > 0])
    total_trades = len(df_trades)
    win_rate = wins / total_trades if total_trades > 0 else 0
    total_pnl = df_trades['net_pnl_pct'].sum()

    # Sharpe
    std_pnl = df_trades['net_pnl_pct'].std()
    sharpe = (df_trades['net_pnl_pct'].mean() / std_pnl) * np.sqrt(total_trades) \
        if std_pnl > 0 and total_trades > 1 else 0.0

    # Max drawdown from equity curve
    eq = np.array(equity_curve)
    peak = np.maximum.accumulate(eq)
    drawdowns = (peak - eq) / peak * 100.0
    max_dd = np.max(drawdowns)

    # Stop-loss / margin call counts
    stop_count = len(df_trades[df_trades['reason'] == 'STOP_LOSS'])
    mc_count = len(df_trades[df_trades['reason'] == 'MARGIN_CALL'])

    return {
        'entry_z': entry_z,
        'exit_z': exit_z,
        'max_hold_min': max_hold_min,
        'stop_loss_z': stop_loss_z,
        'total_trades': total_trades,
        'win_rate': round(win_rate * 100, 2),
        'total_pnl_pct': round(total_pnl, 4),
        'sharpe': round(sharpe, 2),
        'max_drawdown_pct': round(max_dd, 2),
        'avg_mae_pct': round(df_trades['mae_pct'].mean(), 4),
        'avg_mfe_pct': round(df_trades['mfe_pct'].mean(), 4),
        'stop_loss_count': stop_count,
        'margin_call_count': mc_count,
    }


# ── Helpers ─────────────────────────────────────────────────────────────────

def find_latest_file(platform, asset):
    candidates = sorted(glob.glob(f"data/{platform}_{asset}_1m_*.csv"))
    return candidates[-1] if candidates else None


def print_grid_table(title, df_slice, cols=None):
    if cols is None:
        cols = ['entry_z', 'exit_z', 'max_hold_min', 'stop_loss_z',
                'total_trades', 'win_rate', 'total_pnl_pct', 'sharpe',
                'max_drawdown_pct', 'stop_loss_count']
    print(f"\n─── {title} ───")
    print(df_slice[cols].to_string(index=False))


# ── Main ────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Backtest the PAXG/XAUT cointegration spread strategy (v2)"
    )
    parser.add_argument("--paxg-platform", default="Aster",
                        choices=["Hyperliquid", "Aster", "dYdX"])
    parser.add_argument("--xaut-platform", default="Aster",
                        choices=["Hyperliquid", "Aster", "dYdX"])
    parser.add_argument("--rolling-window", type=int, default=120,
                        help="Rolling window in minutes for Z-score (default: 120)")

    # Single-run params
    parser.add_argument("--entry-z", type=float, default=None)
    parser.add_argument("--exit-z", type=float, default=None)
    parser.add_argument("--max-hold", type=int, default=None)
    parser.add_argument("--stop-loss-z", type=float, default=None)

    # Risk / sizing
    parser.add_argument("--fees-bps", type=float, default=5.0,
                        help="Round-trip taker fee in bps (default: 5.0 for Aster)")
    parser.add_argument("--leverage", type=float, default=1.0,
                        help="Leverage multiplier (default: 1.0 = spot)")
    parser.add_argument("--position-size", default="fixed",
                        choices=["fixed", "kelly"])
    parser.add_argument("--position-value", type=float, default=1000.0,
                        help="Notional per trade in dollars (default: 1000)")
    parser.add_argument("--fast", action="store_true",
                        help="Use reduced grid for quick iteration")

    args_cli = parser.parse_args()

    # ── Load data ────────────────────────────────────────────────────────
    paxg_file = find_latest_file(args_cli.paxg_platform, "PAXG")
    xaut_file = find_latest_file(args_cli.xaut_platform, "XAUT")

    if paxg_file is None or xaut_file is None:
        print(f"ERROR: Missing data for {args_cli.paxg_platform}/PAXG "
              f"or {args_cli.xaut_platform}/XAUT")
        print("Run: python cointegration/data_fetcher.py --all-exchanges --days 60")
        return

    print(f"Loading: {paxg_file}")
    print(f"Loading: {xaut_file}")

    paxg = pd.read_csv(paxg_file, index_col='datetime', parse_dates=True)
    xaut = pd.read_csv(xaut_file, index_col='datetime', parse_dates=True)

    paxg_col = 'close' if 'close' in paxg.columns else 'c'
    xaut_col = 'close' if 'close' in xaut.columns else 'c'

    df = pd.DataFrame({'PAXG': paxg[paxg_col], 'XAUT': xaut[xaut_col]})
    df = df.dropna()

    if len(df) < 100:
        print(f"ERROR: Only {len(df)} overlapping rows. Need >= 100.")
        return

    print(f"Aligned data: {len(df):,} rows")

    # ── Cointegration regression ─────────────────────────────────────────
    df['log_PAXG'] = np.log(df['PAXG'])
    df['log_XAUT'] = np.log(df['XAUT'])

    X = sm.add_constant(df['log_XAUT'])
    y = df['log_PAXG']
    model = sm.OLS(y, X).fit()
    alpha = model.params['const']
    beta = model.params['log_XAUT']

    print(f"\nOLS: alpha={alpha:.6f}, beta={beta:.4f}, R²={model.rsquared:.4f}")

    # ADF test
    spread_test = df['log_PAXG'] - beta * df['log_XAUT'] - alpha
    adf_result = adfuller(spread_test.dropna(), autolag='AIC')
    print(f"ADF: stat={adf_result[0]:.4f}, p-value={adf_result[1]:.2e}")

    df['spread'] = spread_test

    # Half-life
    half_life_mins = calculate_half_life(df['spread'])
    print(f"Half-Life (OU): {half_life_mins:.2f} min")

    # Rolling Z-score
    window = args_cli.rolling_window
    df['spread_mean'] = df['spread'].rolling(window=window).mean()
    df['spread_std'] = df['spread'].rolling(window=window).std()
    df['z_score'] = (df['spread'] - df['spread_mean']) / df['spread_std']

    fee = args_cli.fees_bps
    lev = args_cli.leverage
    psize_mode = args_cli.position_size
    pval = args_cli.position_value

    # ── Single Simulation ────────────────────────────────────────────────
    if (args_cli.entry_z is not None and args_cli.exit_z is not None
            and args_cli.max_hold is not None and args_cli.stop_loss_z is not None):
        print(f"\n─── Single Simulation ───")
        print(f"ENTRY_Z={args_cli.entry_z}, EXIT_Z={args_cli.exit_z}, "
              f"MAX_HOLD={args_cli.max_hold}min, STOP_LOSS_Z={args_cli.stop_loss_z}")
        print(f"Fee={fee}bps, Leverage={lev}x, Sizing={psize_mode}, "
              f"Position=${pval:,.0f}")

        trades, eq_curve = simulate_strategy(
            df, args_cli.entry_z, args_cli.exit_z, args_cli.max_hold,
            args_cli.stop_loss_z, args_cli.entry_z - 0.2, beta,
            lev, fee, psize_mode, pval
        )

        if trades:
            df_t = pd.DataFrame(trades)
            wins = len(df_t[df_t['net_pnl_pct'] > 0])
            print(f"\nTrades: {len(trades)}")
            print(f"Win Rate: {wins/len(trades)*100:.1f}%")
            print(f"Total Net PnL: {df_t['net_pnl_pct'].sum():.4f}%")
            print(f"Gross PnL: {df_t['gross_pnl_pct'].sum():.4f}%")
            print(f"Fees Paid: {df_t['fee_pct'].sum():.4f}%")
            print(f"Avg MAE: {df_t['mae_pct'].mean():.4f}%  "
                  f"Avg MFE: {df_t['mfe_pct'].mean():.4f}%")

            reasons = df_t['reason'].value_counts()
            for r, c in reasons.items():
                print(f"  {r}: {c}")

            # Equity curve stats
            eq = np.array(eq_curve)
            peak = np.maximum.accumulate(eq)
            dd = (peak - eq) / peak * 100
            print(f"Max Drawdown: {np.max(dd):.2f}%")
            print(f"Final Equity: ${eq[-1]:,.2f} (from ${pval:,.2f})")

            # Save detailed trade log
            os.makedirs("logs", exist_ok=True)
            platform_tag = f"{args_cli.paxg_platform}_{args_cli.xaut_platform}"
            trade_log = f"logs/trades_{platform_tag}_ez{args_cli.entry_z}_xz{args_cli.exit_z}.csv"
            df_t.to_csv(trade_log, index=False)
            print(f"Trade log saved to {trade_log}")
        else:
            print("No trades executed.")
        return

    # ── Grid Search ──────────────────────────────────────────────────────
    hl = int(half_life_mins) if half_life_mins < 1000 else 60

    if args_cli.fast:
        entry_zs = [0.5, 1.0, 1.5, 2.0, 2.5]
        exit_zs = [0.0, 0.5, 1.0, 1.5]
        stop_loss_zs = [3.0, 5.0, 8.0]
        max_hold_mins = sorted(set([30, 60, 120, 240]))
    else:
        entry_zs = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
        exit_zs = [0.0, 0.3, 0.5, 1.0, 1.5]
        stop_loss_zs = [3.0, 4.0, 5.0, 6.0, 8.0]
        base_holds = [15, 30, 60, 120, 240]
        if hl not in base_holds and hl > 0 and hl < 300:
            base_holds.append(int(hl))
        max_hold_mins = sorted(set(base_holds))

    grid = list(itertools.product(entry_zs, exit_zs, max_hold_mins, stop_loss_zs))
    total_combos = len(grid)
    print(f"\nGrid search: {total_combos:,} combos "
          f"({len(entry_zs)} ez × {len(exit_zs)} xz × "
          f"{len(max_hold_mins)} mh × {len(stop_loss_zs)} sl)")

    args_list = [
        (df, ez, xz, mhm, slz, ez - 0.2, beta, lev, fee, psize_mode, pval)
        for ez, xz, mhm, slz in grid
    ]

    n_workers = min(multiprocessing.cpu_count(), 8)
    est_sec = total_combos * 0.5 / n_workers
    print(f"Running with {n_workers} workers — est. {est_sec:.0f}s")

    start_time = time.time()
    results = []

    with ProcessPoolExecutor(max_workers=n_workers) as executor:
        for i, res in enumerate(executor.map(evaluate_params, args_list)):
            results.append(res)
            if (i + 1) % 50 == 0:
                print(f"  {i+1}/{total_combos} done "
                      f"({(i+1)/total_combos*100:.0f}%)")

    elapsed = time.time() - start_time
    print(f"Grid search completed in {elapsed:.1f}s "
          f"({total_combos/elapsed:.0f} combos/sec)")

    df_res = pd.DataFrame(results)
    df_res = df_res[df_res['total_trades'] > 0]

    if df_res.empty:
        print("No profitable trades in any parameter combination.")
        return

    df_sorted = df_res.sort_values(by='total_pnl_pct', ascending=False)
    df_sharpe = df_res.sort_values(by='sharpe', ascending=False)
    df_dd = df_res.sort_values(by='max_drawdown_pct', ascending=True)

    cols_display = ['entry_z', 'exit_z', 'max_hold_min', 'stop_loss_z',
                    'total_trades', 'win_rate', 'total_pnl_pct', 'sharpe',
                    'max_drawdown_pct', 'stop_loss_count']

    print_grid_table("Top 10 by Total Net PnL", df_sorted.head(10), cols_display)
    print_grid_table("Top 10 by Sharpe Ratio", df_sharpe.head(10), cols_display)
    print_grid_table("Top 10 by Lowest Drawdown", df_dd.head(10), cols_display)

    # Best overall (Sharpe)
    best = df_sharpe.iloc[0]
    print(f"\n─── Best Config (Max Sharpe) ───")
    print(f"ENTRY_Z={best['entry_z']}, EXIT_Z={best['exit_z']}, "
          f"MAX_HOLD={best['max_hold_min']}min, STOP_LOSS_Z={best['stop_loss_z']}")
    print(f"Trades={best['total_trades']}, Win={best['win_rate']}%, "
          f"Net PnL={best['total_pnl_pct']}%, Sharpe={best['sharpe']}")
    print(f"Max DD={best['max_drawdown_pct']}%, "
          f"Stop-losses={best['stop_loss_count']}")

    # Fee impact
    top_gross = df_res.assign(
        gross_est=lambda d: d['total_pnl_pct'] + d['total_trades'] * fee / 100.0
    ).sort_values(by='gross_est', ascending=False)

    print(f"\n─── Fee Impact ───")
    print(f"Fee per trade: {fee/100:.4f}% (round-trip)")
    print(f"Avg gross PnL (top 10): "
          f"{top_gross.head(10)['gross_est'].mean():.2f}%")

    # Save grid results
    os.makedirs("data", exist_ok=True)
    platform_tag = f"{args_cli.paxg_platform}_{args_cli.xaut_platform}"
    ts = datetime.now().strftime("%Y%m%d_%H%M")
    grid_csv = f"data/grid_results_{platform_tag}_{ts}.csv"
    df_res.sort_values(by='sharpe', ascending=False).to_csv(grid_csv, index=False)
    print(f"\nFull grid results saved to {grid_csv}")

    # Save best params
    with open("data/optimal_params.json", "w") as f:
        json.dump({
            "ENTRY_Z": float(best['entry_z']),
            "EXIT_Z": float(best['exit_z']),
            "MAX_HOLD_MIN": int(best['max_hold_min']),
            "STOP_LOSS_Z": float(best['stop_loss_z']),
            "BETA": float(beta),
            "ALPHA": float(alpha),
            "FEES_BPS": fee,
            "LEVERAGE": lev,
            "POSITION_SIZE_MODE": psize_mode,
            "PAXG_PLATFORM": args_cli.paxg_platform,
            "XAUT_PLATFORM": args_cli.xaut_platform,
        }, f, indent=2)
    print(f"Saved optimal params to data/optimal_params.json")


if __name__ == "__main__":
    main()
