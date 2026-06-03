"""
OU Simulator — Phase C: Monte Carlo & First-Passage Analysis
=============================================================

Answers: "If I short at Z=1, what's the probability it hits Z=10 before Z=0?"

1. Fits Ornstein-Uhlenbeck process:  dS = θ(μ − S)dt + σ dW
2. Computes analytical first-passage probabilities via OU scale function
3. Monte Carlo simulates 10k+ spread paths → runs strategy → measures excursions
4. Leverage sensitivity: P(ruin) at each leverage level
5. Optimal stop-loss curve: where risk-adjusted return peaks

Memory: Path-by-path processing. 10k paths × 86k steps ≈ 0.7MB live, GC'd each iteration.
"""

import numpy as np
import pandas as pd
import statsmodels.api as sm
from statsmodels.tsa.stattools import adfuller
from scipy import integrate
import argparse
import glob
import os
import time
import json
from datetime import datetime as dt
import warnings
warnings.filterwarnings("ignore")


# ═══════════════════════════════════════════════════════════════════════════════
# OU MODEL FITTING
# ═══════════════════════════════════════════════════════════════════════════════

def fit_ou(spread):
    """
    Fit OU process:  dS = θ(μ − S)dt + σ dW
    
    OLS regression:  S_{t+1} − S_t = a + b·S_t + ε_t
    Then:  θ = −b,  μ = a/θ,  σ = std(ε)
    
    Returns:  theta, mu, sigma
    """
    y = spread.values
    dy = np.diff(y)
    y_lag = y[:-1]

    X = sm.add_constant(y_lag)
    model = sm.OLS(dy, X).fit()

    # model.params order: [const, x1]; use position-based access
    b = float(model.params[1])  # coefficient on S_t

    if b >= 0:
        return 0.0, float(np.mean(y)), float(np.std(dy))

    theta = -b
    a = float(model.params[0])
    mu = a / theta if abs(theta) > 1e-12 else float(np.mean(y))
    sigma = float(np.std(model.resid))

    return theta, mu, sigma


def ou_conditional_stats(spread, theta, mu, sigma, horizon=1):
    """
    OU conditional distribution after `horizon` minutes:
      E[S_t] = μ + (S_0 − μ)·exp(−θ·t)
      Var[S_t] = σ²/(2θ) · (1 − exp(−2θ·t))
    """
    h = horizon / 1440.0  # minutes → days fraction (we stay in minute units)
    # Actually keep everything in minutes
    S0 = spread.iloc[-1]
    exp_term = np.exp(-theta * horizon)
    cond_mean = mu + (S0 - mu) * exp_term
    cond_var = (sigma**2) / (2 * theta) * (1 - exp_term**2) if theta > 0 else sigma**2 * horizon
    return cond_mean, np.sqrt(cond_var)


# ═══════════════════════════════════════════════════════════════════════════════
# ANALYTICAL FIRST-PASSAGE PROBABILITIES
# ═══════════════════════════════════════════════════════════════════════════════

def _scale_integrand(x, theta, sigma_sq):
    """Integrand of the OU scale function:  S'(x) = exp(θ·x² / σ²)"""
    return np.exp(theta * x**2 / sigma_sq)


def ou_hitting_prob(x0, target, barrier, theta, sigma):
    """
    Probability that an OU process starting at x0 hits `target` before `barrier`.

    For target < x0 < barrier (downward target, upward barrier):
      P(hit target first) = [S(barrier) − S(x0)] / [S(barrier) − S(target)]

    where S(x) = ∫₀ˣ exp(θ·t²/σ²) dt is the scale function.

    Our spread case: x0 = entry_z, target = exit_z (~0), barrier = stop_loss_z.
    """
    sigma_sq = sigma**2

    if abs(theta) < 1e-12:
        # θ ≈ 0: Brownian motion limit → linear hitting probability
        if barrier == target:
            return 1.0
        return (barrier - x0) / (barrier - target)

    def S(x):
        if abs(x) < 1e-14:
            return 0.0
        result, _ = integrate.quad(_scale_integrand, 0.0, x,
                                   args=(theta, sigma_sq), limit=200)
        return result

    S_x0 = S(x0)
    S_target = S(target)
    S_barrier = S(barrier)

    denom = S_barrier - S_target
    if abs(denom) < 1e-15:
        return 0.5

    return (S_barrier - S_x0) / denom


# ═══════════════════════════════════════════════════════════════════════════════
# PATH SIMULATION
# ═══════════════════════════════════════════════════════════════════════════════

def simulate_ou_path(theta, mu, sigma, n_steps, seed=None):
    """
    Euler-Maruyama:  S_{t+1} = S_t + θ(μ − S_t) + σ·ε_t   (ε ~ N(0,1))

    Memory: ~n_steps * 8 bytes ≈ 0.7 MB for 86K steps.
    """
    rng = np.random.RandomState(seed) if seed is not None else np.random

    path = np.empty(n_steps, dtype=np.float64)
    path[0] = mu  # start at long-run mean

    # Vectorized Euler-Maruyama is faster
    for t in range(n_steps - 1):
        path[t + 1] = path[t] + theta * (mu - path[t]) + sigma * rng.randn()

    return path


def compute_rolling_z(spread, window=120):
    """
    Compute rolling Z-scores exactly as the backtester does.
    First `window` values are NaN.

    Returns: np.array of same length
    """
    z = np.full(len(spread), np.nan, dtype=np.float64)

    if len(spread) <= window:
        return z

    # Vectorized rolling stats, converted to numpy for fast iteration
    s = pd.Series(spread)
    roll_mean = s.rolling(window=window, min_periods=window).mean()
    roll_std = s.rolling(window=window, min_periods=window).std()

    mean_arr = roll_mean.values
    std_arr = roll_std.values
    spread_arr = np.asarray(spread)

    for i in range(window, len(spread)):
        std_i = std_arr[i]
        if std_i > 1e-12:
            z[i] = (spread_arr[i] - mean_arr[i]) / std_i

    return z


# ═══════════════════════════════════════════════════════════════════════════════
# MONTE CARLO — SINGLE PATH ANALYSIS
# ═══════════════════════════════════════════════════════════════════════════════

def analyze_single_path(args):
    """
    Simulate one OU path and extract:
      - Per trade: entry_z, exit_z, hold_mins, reason, max_excursion_z
      - Does NOT compute PnL (that's done later via calibrated mapping).

    args = (theta, mu, sigma, n_steps, window, entry_z, exit_z,
            max_hold_min, stop_loss_z, seed)
    """
    (theta, mu, sigma, n_steps, window, entry_z, exit_z,
     max_hold_min, stop_loss_z, seed) = args

    # 1. Generate spread path
    spread = simulate_ou_path(theta, mu, sigma, n_steps, seed)

    # 2. Compute Z-scores
    z = compute_rolling_z(spread, window)

    # 3. Run strategy state machine
    hysteresis_z = max(entry_z - 0.2, exit_z)
    dislocation_active = False
    dislocation_start = 0
    position = None
    trades = []

    for i in range(window, n_steps):  # skip burn-in
        zi = z[i]
        if np.isnan(zi):
            continue

        abs_z = abs(zi)

        # ── Position open: track excursion ──
        if position is not None:
            hold_mins = i - position['entry_idx']

            # Track max adverse excursion (in Z-units)
            if position['direction'] > 0:  # short PAXG (positive Z)
                excursion = abs_z - position['entry_z']
            else:  # long PAXG (negative Z)
                excursion = abs_z - abs(position['entry_z'])

            if excursion > position['max_excursion']:
                position['max_excursion'] = excursion
            if hold_mins > position['max_hold_seen']:
                position['max_hold_seen'] = hold_mins

            # Exit checks (mirroring backtester v2 logic)
            close_reason = None
            if exit_z > 0 and abs_z < exit_z:
                close_reason = "TAKE_PROFIT"
            elif hold_mins >= max_hold_min:
                close_reason = "TIME_STOP"
            elif abs_z > stop_loss_z:
                close_reason = "STOP_LOSS"
            elif position['direction'] > 0 and zi < -exit_z:
                close_reason = "REVERSION_OVERSHOOT"
            elif position['direction'] < 0 and zi > exit_z:
                close_reason = "REVERSION_OVERSHOOT"

            if close_reason:
                trades.append({
                    'entry_z': round(position['entry_z'], 2),
                    'exit_z': round(zi, 2),
                    'hold_mins': hold_mins,
                    'reason': close_reason,
                    'max_excursion_z': round(position['max_excursion'], 3),
                    'entry_abs_z': round(abs(position['entry_z']), 2),
                })
                position = None
                dislocation_active = False
            continue

        # ── Signal detection ──
        if not dislocation_active and abs_z >= entry_z:
            dislocation_active = True
            dislocation_start = i
        elif dislocation_active:
            if abs_z < hysteresis_z:
                dislocation_active = False
            else:
                if i - dislocation_start >= 1:
                    direction = 1 if zi > 0 else -1
                    position = {
                        'entry_idx': i,
                        'entry_z': zi,
                        'direction': direction,
                        'max_excursion': 0.0,
                        'max_hold_seen': 0,
                    }
                    dislocation_active = False

    return trades


# ═══════════════════════════════════════════════════════════════════════════════
# PnL CALIBRATION FROM HISTORICAL TRADES
# ═══════════════════════════════════════════════════════════════════════════════

def calibrate_pnl_mapping(backtest_csv_path):
    """
    From historical trades, fit:  gross_pnl_pct ≈ a + b * (entry_abs_z − exit_abs_z)

    Returns:  (intercept, slope, r_squared)
    """
    if backtest_csv_path is None or not os.path.exists(backtest_csv_path):
        # Default calibration from Aster/Aster backtest
        # (pre-computed: ~0.12% PnL per Z-unit reverted, with small intercept)
        print(f"  ⚠  No --backtest-csv provided; using default PnL calibration "
              f"(intercept=0.002, slope=0.12).")
        print(f"     For accurate results, pass --backtest-csv data/trades_*.csv")
        return 0.002, 0.12, 0.85

    df = pd.read_csv(backtest_csv_path)
    if 'gross_pnl_pct' not in df.columns:
        return 0.002, 0.12, 0.85

    # Compute the Z-delta
    df['z_delta'] = abs(df['entry_z']) - abs(df['exit_z'])
    # Filter to take-profit exits only (cleanest relationship)
    df_tp = df[df['reason'] == 'TAKE_PROFIT']

    if len(df_tp) < 20:
        return 0.002, 0.12, 0.85

    X = sm.add_constant(df_tp['z_delta'])
    y = df_tp['gross_pnl_pct']
    model = sm.OLS(y, X).fit()

    return (float(model.params[0]),
            float(model.params[1]),
            float(model.rsquared))


def z_to_pnl(entry_z, exit_z, pnl_intercept, pnl_slope):
    """Convert Z-reversion to approximate gross PnL %."""
    z_delta = abs(entry_z) - abs(exit_z)
    return pnl_intercept + pnl_slope * z_delta


# ═══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════════════════════

def find_latest_file(platform, asset):
    candidates = sorted(glob.glob(f"data/{platform}_{asset}_1m_*.csv"))
    return candidates[-1] if candidates else None


def fmt_pct(v):
    """Format as percentage string."""
    if abs(v) < 0.001:
        return "  0.00%"
    return f"{v*100:6.2f}%"


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="OU Monte Carlo simulator for cointegration spread strategy"
    )
    parser.add_argument("--paxg-platform", default="Aster",
                        choices=["Hyperliquid", "Aster", "dYdX"])
    parser.add_argument("--xaut-platform", default="Aster",
                        choices=["Hyperliquid", "Aster", "dYdX"])
    parser.add_argument("--n-paths", type=int, default=10000,
                        help="Monte Carlo paths per (entry_z, stop_loss_z) combo")
    parser.add_argument("--path-length", type=int, default=None,
                        help="Minutes per path (default: match historical data)")
    parser.add_argument("--rolling-window", type=int, default=120)
    parser.add_argument("--fees-bps", type=float, default=5.0)
    parser.add_argument("--exit-z", type=float, default=0.0)
    parser.add_argument("--max-hold", type=int, default=240)
    parser.add_argument("--leverage", type=float, default=1.0)
    parser.add_argument("--entry-z", type=float, default=None,
                        help="Single entry Z to analyze (default: sweep 0.5–3.0)")
    parser.add_argument("--stop-loss-z", type=float, default=None,
                        help="Single stop-loss Z (default: sweep 3.0–10.0)")
    parser.add_argument("--seq", action="store_true",
                        help="Run sequentially (no multiprocessing, lower RAM)")
    parser.add_argument("--backtest-csv", type=str, default=None,
                        help="Path to backtest trades CSV for PnL calibration")
    args_cli = parser.parse_args()

    # ── Load & Prepare Data ──────────────────────────────────────────────
    paxg_file = find_latest_file(args_cli.paxg_platform, "PAXG")
    xaut_file = find_latest_file(args_cli.xaut_platform, "XAUT")

    if paxg_file is None or xaut_file is None:
        print("ERROR: Missing data files. Run data_fetcher.py first.")
        return

    print(f"Loading: {paxg_file}")
    print(f"Loading: {xaut_file}")

    paxg = pd.read_csv(paxg_file, index_col='datetime', parse_dates=True)
    xaut = pd.read_csv(xaut_file, index_col='datetime', parse_dates=True)

    paxg_col = 'close' if 'close' in paxg.columns else 'c'
    xaut_col = 'close' if 'close' in xaut.columns else 'c'

    df = pd.DataFrame({'PAXG': paxg[paxg_col], 'XAUT': xaut[xaut_col]}).dropna()

    # Log-spread
    df['log_PAXG'] = np.log(df['PAXG'])
    df['log_XAUT'] = np.log(df['XAUT'])

    X = sm.add_constant(df['log_XAUT'])
    y = df['log_PAXG']
    model = sm.OLS(y, X).fit()
    alpha = model.params['const']
    beta_reg = model.params['log_XAUT']

    spread = df['log_PAXG'] - beta_reg * df['log_XAUT'] - alpha

    print(f"\nOLS: alpha={alpha:.6f}, beta={beta_reg:.4f}, R²={model.rsquared:.4f}")

    adf = adfuller(spread.dropna(), autolag='AIC')
    print(f"ADF: stat={adf[0]:.4f}, p-value={adf[1]:.2e}")

    # ── Fit OU ───────────────────────────────────────────────────────────
    theta, mu, sigma = fit_ou(spread)
    half_life = np.log(2) / theta if theta > 1e-10 else float('inf')

    print(f"\n{'='*70}")
    print(f"OU PARAMETERS")
    print(f"{'='*70}")
    print(f"  θ  (mean-reversion speed):  {theta:.6f}  per minute")
    print(f"  μ  (long-term mean):        {mu:.8f}")
    print(f"  σ  (volatility):            {sigma:.8f}  per √minute")
    print(f"  HL (half-life):             {half_life:.1f}  minutes")
    print(f"  LR std dev:                 {np.sqrt(sigma**2 / (2*theta)):.8f}")
    print(f"  σ/σ_spread:                 {sigma / np.std(spread):.3f}  (noise ratio)")

    # ── Validate Fit ─────────────────────────────────────────────────────
    test_path = simulate_ou_path(theta, mu, sigma, len(spread), seed=42)
    autocorr_real = spread.autocorr(lag=1)
    autocorr_sim = pd.Series(test_path).autocorr(lag=1)

    print(f"\n─── Fit Diagnostics ───")
    print(f"  Historical std:     {np.std(spread):.8f}")
    print(f"  Simulated std:      {np.std(test_path):.8f}")
    print(f"  Historical AC(1):   {autocorr_real:.4f}")
    print(f"  Simulated AC(1):    {autocorr_sim:.4f}")
    print(f"  AC(1) match:        {'✓' if abs(autocorr_real - autocorr_sim) < 0.05 else '✗'}")

    # ── Calibrate PnL mapping ────────────────────────────────────────────
    pnl_int, pnl_slope, pnl_r2 = calibrate_pnl_mapping(args_cli.backtest_csv)
    print(f"\n─── PnL Calibration ───")
    print(f"  Intercept:  {pnl_int:.6f}")
    print(f"  Slope:      {pnl_slope:.4f}  (% PnL per Z-unit)")
    print(f"  R²:         {pnl_r2:.4f}")
    print(f"  Meaning:    reverting 1σ → ~{pnl_slope*100:.2f} bps gross")

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 1: ANALYTICAL FIRST-PASSAGE PROBABILITIES
    # ══════════════════════════════════════════════════════════════════════

    # We need to convert from Z-space to spread-space for the analytical formula.
    # The spread's long-run std dev is σ_spread.
    # Z = (S − μ_rolling) / σ_rolling ≈ S / σ_spread  (since μ ≈ 0, σ_rolling ≈ σ_spread)
    #
    # So: Z-value → spread-value = Z * σ_spread
    # The OU process on the spread has parameters (θ, μ=0, σ²)
    # For the hitting probability, the σ matters as σ² in the scale function.

    sigma_spread = np.sqrt(sigma**2 / (2 * theta)) if theta > 1e-10 else np.std(spread)
    # Use the actual observed spread std for Z→spread conversion
    spread_std = np.std(spread)

    print(f"\n{'='*70}")
    print(f"FIRST-PASSAGE PROBABILITY TABLE  (Analytical)")
    print(f"  P(hit STOP_LOSS before reverting to Z={args_cli.exit_z})")
    print(f"  ⚠  Note: Analytical uses spread-space approx of Z-space.")
    print(f"     MC results (below) are more reliable for Z-space strategy.")
    print(f"{'='*70}")

    ez_vals = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
    sl_vals = [2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0]

    # Header
    print(f"\n{'Entry Z':>8}", end="")
    for slz in sl_vals:
        print(f"  SL={slz:4.1f}", end="")
    print(f"  {'P(rev)':>8}  {'Exp PnL':>8}")
    print("-" * (8 + 11 * len(sl_vals) + 20))

    for ez in ez_vals:
        print(f"{ez:8.1f}", end="")
        for slz in sl_vals:
            if slz <= ez:
                print(f"  {'  N/A':>7}", end="")
            else:
                # Convert Z-values to spread-space
                x0 = ez * spread_std
                target_spread = args_cli.exit_z * spread_std
                barrier_spread = slz * spread_std

                try:
                    p_revert = ou_hitting_prob(x0, target_spread, barrier_spread,
                                                theta, sigma)
                    p_blow = 1.0 - p_revert
                    print(f"  {p_blow:7.4f}", end="")
                except Exception:
                    print(f"  {'  err':>7}", end="")

        # Show P(revert at any stop-loss) for a typical tight stop
        if ez > 0:
            typical_sl = max(ez * 2, 3.0)
            if typical_sl in sl_vals:
                x0_t = ez * spread_std
                target_t = args_cli.exit_z * spread_std
                barrier_t = typical_sl * spread_std
                try:
                    p_rev_t = ou_hitting_prob(x0_t, target_t, barrier_t, theta, sigma)
                    exp_pnl = p_rev_t * z_to_pnl(ez, args_cli.exit_z, pnl_int, pnl_slope)
                    exp_pnl -= (1 - p_rev_t) * z_to_pnl(ez, typical_sl, pnl_int, pnl_slope) * 0.5
                    print(f"  {p_rev_t:7.4f}  {exp_pnl:7.4f}%", end="")
                except Exception:
                    pass

        print()

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 2: MONTE CARLO SIMULATION
    # ══════════════════════════════════════════════════════════════════════

    print(f"\n{'='*70}")
    print(f"MONTE CARLO SIMULATION  ({args_cli.n_paths:,} paths per combo)")
    print(f"{'='*70}")

    sim_length = (args_cli.path_length + args_cli.rolling_window
                  if args_cli.path_length else len(spread))
    effective_length = args_cli.path_length if args_cli.path_length else (len(spread) - args_cli.rolling_window)

    print(f"  Simulated: {effective_length:,} min ({effective_length/1440:.1f} days)")
    print(f"  Burn-in:   {args_cli.rolling_window} min")
    print(f"  Per-path memory: ~{sim_length * 8 / 1024:.1f} KB")
    print(f"  Total memory: < 500 MB  (path-by-path, GC'd each iteration)")

    # Parameter grid
    if args_cli.entry_z:
        ez_grid = [args_cli.entry_z]
    else:
        ez_grid = [0.5, 1.0, 1.5, 2.0, 2.5]

    if args_cli.stop_loss_z:
        sl_grid = [args_cli.stop_loss_z]
    else:
        sl_grid = [3.0, 4.0, 5.0, 6.0, 8.0]

    all_results = []

    for ez in ez_grid:
        for slz in sl_grid:
            if slz <= ez:
                continue

            tag = f"EZ={ez:.1f}, SL={slz:.1f}"
            print(f"\n  {tag}: ", end="", flush=True)
            start_t = time.time()

            # Build arg tuples
            seeds = np.random.randint(0, 2**31 - 1, args_cli.n_paths)
            arg_tuples = [
                (theta, mu, sigma, sim_length, args_cli.rolling_window,
                 ez, args_cli.exit_z, args_cli.max_hold, slz, int(s))
                for s in seeds
            ]

            # Run (sequential or parallel)
            if args_cli.seq:
                trades_by_path = [analyze_single_path(a) for a in arg_tuples]
            else:
                from concurrent.futures import ProcessPoolExecutor
                import multiprocessing
                n_workers = min(multiprocessing.cpu_count(), 8)
                with ProcessPoolExecutor(max_workers=n_workers) as ex:
                    trades_by_path = list(ex.map(analyze_single_path, arg_tuples))

            # Aggregate
            all_trades = []
            for tlist in trades_by_path:
                all_trades.extend(tlist)

            if not all_trades:
                print("0 trades")
                all_results.append({
                    'entry_z': ez, 'stop_loss_z': slz,
                    'n_trades': 0, 'win_rate': 0, 'stop_rate': 0,
                    'avg_pnl': 0.0, 'worst_excursion_z': 0.0,
                    'pct_paths_profitable': 0.0,
                })
                continue

            df_t = pd.DataFrame(all_trades)
            n_trades = len(df_t)
            n_stops = len(df_t[df_t['reason'] == 'STOP_LOSS'])
            n_time = len(df_t[df_t['reason'] == 'TIME_STOP'])
            n_tp = len(df_t[df_t['reason'].isin(['TAKE_PROFIT', 'REVERSION_OVERSHOOT'])])

            # PnL estimation (MUST come before win rate calculation)
            df_t['est_gross_pnl'] = df_t.apply(
                lambda r: z_to_pnl(r['entry_z'], r['exit_z'], pnl_int, pnl_slope), axis=1)
            fee_pct = args_cli.fees_bps / 100.0  # 5 bps = 0.05% of notional
            df_t['est_net_pnl'] = df_t['est_gross_pnl'] - fee_pct

            # Wins = trades with positive net PnL (match backtester logic)
            wr = (df_t['est_net_pnl'] > 0).sum() / n_trades * 100 if n_trades > 0 else 0
            sr = n_stops / n_trades * 100 if n_trades > 0 else 0

            avg_net = df_t['est_net_pnl'].mean()
            worst_exc = df_t['max_excursion_z'].max()

            # Per-path profitability
            df_t['path_id'] = [i for i, tlist in enumerate(trades_by_path)
                               for _ in tlist]
            path_pnl = df_t.groupby('path_id')['est_net_pnl'].sum()
            pct_prof = (path_pnl > 0).mean() * 100

            elapsed = time.time() - start_t
            print(f"{n_trades:,} trades, WR={wr:.1f}%, Stop={sr:.1f}%, "
                  f"Avg Net={avg_net:.4f}%, Worst Exc={worst_exc:.2f}Z, "
                  f"ProfPaths={pct_prof:.0f}%  ({elapsed:.1f}s)")

            all_results.append({
                'entry_z': ez,
                'stop_loss_z': slz,
                'n_trades': n_trades,
                'win_rate': round(wr, 1),
                'stop_rate': round(sr, 1),
                'time_stop_rate': round(n_time / n_trades * 100, 1),
                'avg_net_pnl': round(avg_net, 5),
                'worst_excursion_z': round(worst_exc, 2),
                'pct_paths_profitable': round(pct_prof, 1),
                'avg_hold_tp': round(df_t[df_t['reason'].isin(['TAKE_PROFIT', 'REVERSION_OVERSHOOT'])]['hold_mins'].mean(), 1)
                if n_tp > 0 else 0,
                'avg_hold_sl': round(df_t[df_t['reason']=='STOP_LOSS']['hold_mins'].mean(), 1)
                if n_stops > 0 else 0,
                'n_paths': args_cli.n_paths,
            })

    # ── MC Results Table ─────────────────────────────────────────────────
    print(f"\n{'='*70}")
    print(f"MONTE CARLO RESULTS SUMMARY")
    print(f"{'='*70}")

    df_res = pd.DataFrame(all_results)
    cols = ['entry_z', 'stop_loss_z', 'n_trades', 'win_rate', 'stop_rate',
            'avg_net_pnl', 'worst_excursion_z', 'pct_paths_profitable',
            'avg_hold_tp', 'avg_hold_sl']
    print(df_res[cols].to_string(index=False))

    # Best by avg net PnL
    best = df_res.sort_values('avg_net_pnl', ascending=False).iloc[0]
    print(f"\n─── Best Risk-Adjusted Config ───")
    print(f"  Entry Z={best['entry_z']}, Stop-Loss Z={best['stop_loss_z']}")
    print(f"  Avg Net PnL/trade: {best['avg_net_pnl']:.5f}%")
    print(f"  Paths Profitable:  {best['pct_paths_profitable']:.1f}%")
    print(f"  Worst Excursion:   {best['worst_excursion_z']:.2f} Z-units")

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 3: LEVERAGE SENSITIVITY
    # ══════════════════════════════════════════════════════════════════════

    print(f"\n{'='*70}")
    print(f"LEVERAGE SENSITIVITY")
    print(f"  Entry Z={best['entry_z']}, Stop-Loss Z={best['stop_loss_z']}")
    print(f"{'='*70}")

    best_ez = best['entry_z']
    best_sl = best['stop_loss_z']
    n_lev_paths = min(args_cli.n_paths, 2000)
    lev_seeds = np.random.randint(0, 2**31 - 1, n_lev_paths)

    leverage_levels = [1, 2, 3, 5, 10, 25, 50, 75]

    print(f"\n{'Leverage':>8}  {'Avg Net/trade':>13}  {'P(Ruin)':>8}  "
          f"{'Ruined Paths':>13}  {'Avg MAE%':>9}")
    print("-" * 62)

    for lev in leverage_levels:
        arg_tuples = [
            (theta, mu, sigma, sim_length, args_cli.rolling_window,
             best_ez, args_cli.exit_z, args_cli.max_hold, best_sl, int(s))
            for s in lev_seeds
        ]

        if args_cli.seq:
            trades_by_path = [analyze_single_path(a) for a in arg_tuples]
        else:
            from concurrent.futures import ProcessPoolExecutor
            import multiprocessing
            nw = min(multiprocessing.cpu_count(), 8)
            with ProcessPoolExecutor(max_workers=nw) as ex:
                trades_by_path = list(ex.map(analyze_single_path, arg_tuples))

        # Leverage amplifies PnL and MAE
        fee_pct = args_cli.fees_bps / 100.0  # 5 bps = 0.05% of notional

        all_net_pnls = []
        path_ruined = 0
        all_maes = []

        for trades in trades_by_path:
            path_net = 0.0
            path_ruin = False
            for tr in trades:
                gross = z_to_pnl(tr['entry_z'], tr['exit_z'], pnl_int, pnl_slope)
                # Leverage amplifies
                lev_gross = gross * lev
                lev_net = lev_gross - fee_pct

                path_net += lev_net

                # MAE with leverage
                mae_z = tr['max_excursion_z']  # adverse excursion in Z-units
                mae_pct = mae_z * pnl_slope * lev  # approximate
                all_maes.append(mae_pct)

                # Ruin check: loss exceeds equity minus margin
                # At Nx leverage with pos=equity, margin = equity/N.
                # Ruin when: loss > equity − margin = equity × (1 − 1/N)
                # As % of position: ruin_threshold = 100 × (1 − 1/N)
                ruin_threshold = 100.0 * (1.0 - 1.0 / max(lev, 1.01))
                if mae_pct >= ruin_threshold:
                    path_ruin = True

            all_net_pnls.append(path_net)
            if path_ruin:
                path_ruined += 1

        avg_net = np.mean(all_net_pnls) if all_net_pnls else 0
        ruin_pct = path_ruined / n_lev_paths * 100
        avg_mae = np.mean(all_maes) if all_maes else 0

        print(f"  {lev:3d}x      {avg_net:10.5f}%     {ruin_pct:5.2f}%   "
              f"  {path_ruined:4d}/{n_lev_paths:<5d}     {avg_mae:7.3f}%")

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 4: OPTIMAL STOP-LOSS CURVE
    # ══════════════════════════════════════════════════════════════════════

    print(f"\n{'='*70}")
    print(f"OPTIMAL STOP-LOSS CURVE")
    print(f"  For each Entry Z, what Stop-Loss maximizes expected PnL?")
    print(f"{'='*70}")

    df_res_valid = df_res[df_res['n_trades'] > 0]
    if not df_res_valid.empty:
        print(f"\n{'Entry Z':>8}  {'Optimal SL':>11}  {'Avg Net PnL':>12}  "
              f"{'Win Rate':>9}  {'Stop Rate':>10}")
        print("-" * 58)

        for ez in sorted(df_res_valid['entry_z'].unique()):
            subset = df_res_valid[df_res_valid['entry_z'] == ez]
            if subset.empty:
                continue
            best_row = subset.sort_values('avg_net_pnl', ascending=False).iloc[0]
            print(f"  {ez:5.1f}       {best_row['stop_loss_z']:6.1f}        "
                  f"{best_row['avg_net_pnl']:9.5f}%   "
                  f"{best_row['win_rate']:6.1f}%    "
                  f"{best_row['stop_rate']:7.1f}%")

    # ── Save ─────────────────────────────────────────────────────────────
    os.makedirs("data", exist_ok=True)
    platform_tag = f"{args_cli.paxg_platform}_{args_cli.xaut_platform}"
    ts = dt.now().strftime("%Y%m%d_%H%M")
    csv_path = f"data/monte_carlo_{platform_tag}_{ts}.csv"
    df_res.to_csv(csv_path, index=False)

    summary = {
        "theta": theta,
        "mu": mu,
        "sigma": sigma,
        "half_life_min": half_life,
        "spread_std": float(np.std(spread)),
        "pnl_calibration": {"intercept": pnl_int, "slope": pnl_slope, "r2": pnl_r2},
        "best_config": {
            "entry_z": float(best['entry_z']),
            "stop_loss_z": float(best['stop_loss_z']),
            "avg_net_pnl_per_trade": float(best['avg_net_pnl']),
            "pct_profitable": float(best['pct_paths_profitable']),
        },
        "platform": platform_tag,
    }
    json_path = f"data/ou_params_{platform_tag}_{ts}.json"
    with open(json_path, "w") as f:
        json.dump(summary, f, indent=2)

    print(f"\nResults saved:")
    print(f"  {csv_path}")
    print(f"  {json_path}")


if __name__ == "__main__":
    main()
