"""
Equity Plots — Backtest Visualization & Compounding Analysis
===========================================================
Generates:
  1. Equity curve over time (fixed vs compound vs kelly sizing)
  2. Drawdown curves
  3. PnL per trade distribution (histogram + density)
  4. Sizing comparison bar chart (Fixed / Compound / Kelly)
  5. Compounding growth visualization (0% / 25% / 50% / 100% reinvest)
  6. Kelly fraction evolution over time

Key fix: Compound = 100% equity reinvestment (fair comparison to fixed $1K).
Kelly = adaptive half-Kelly fraction (capped at 0.5).

Usage:
  python cointegration/equity_plots.py
  python cointegration/equity_plots.py --trade-logs logs/trades_Aster_Aster_ez0.5_xz0.0.csv
"""

import pandas as pd
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
from matplotlib.ticker import FuncFormatter
import argparse
import glob
import os
import sys


# ── Helpers ─────────────────────────────────────────────────────────────────

def load_trades(csv_path):
    """Load trade log and validate columns + data integrity."""
    df = pd.read_csv(csv_path)

    # Validate required columns
    required = ['net_pnl_pct', 'gross_pnl_pct', 'hold_mins', 'reason',
                'entry_z', 'exit_z']
    missing = [c for c in required if c not in df.columns]
    if missing:
        print(f"ERROR: Trade log missing columns: {missing}")
        sys.exit(1)

    # Sanity check: reject anomalous trades (hold > 1 year, PnL > 1000%)
    bad_mask = (
        (df['hold_mins'] > 525_600) |  # > 1 year
        (df['net_pnl_pct'].abs() > 1000) |  # > 1000% PnL
        (~df['reason'].isin(['REVERSION_OVERSHOOT', 'TAKE_PROFIT',
                             'STOP_LOSS', 'TIME_STOP', 'MARGIN_CALL', 'RUIN']))
    )
    n_bad = bad_mask.sum()
    if n_bad > 0:
        print(f"WARNING: Removing {n_bad} anomalous trades from {csv_path}")
        df = df[~bad_mask].reset_index(drop=True)

    return df


def compute_equity_curves(df_trades, start_equity=1000.0,
                          position_value=1000.0):
    """
    Compute THREE equity curves from the same trade log:

    1. FIXED:   constant $position_value notional per trade
    2. COMPOUND: 100% equity reinvested each trade (apples-to-apples with fixed)
    3. KELLY:    adaptive half-Kelly fraction, capped at 50% of equity

    Returns: (eq_fixed, eq_compound, eq_kelly, kelly_history)
    """
    equity_fixed = start_equity
    equity_compound = start_equity
    equity_kelly = start_equity

    eq_fixed_curve = [equity_fixed]
    eq_compound_curve = [equity_compound]
    eq_kelly_curve = [equity_kelly]

    # Kelly adaptive fraction starts at 25%, updates after 10+ trades
    kelly_f = 0.25
    kelly_history = [kelly_f]

    for i, (_, trade) in enumerate(df_trades.iterrows()):
        net_pct = trade['net_pnl_pct'] / 100.0

        # 1. Fixed: constant notional
        equity_fixed += net_pct * position_value

        # 2. Compound: 100% of equity at risk each trade
        equity_compound += net_pct * equity_compound

        # 3. Kelly: adaptive fraction of equity
        equity_kelly += net_pct * kelly_f * equity_kelly

        # Update Kelly fraction from realised returns (half-Kelly, 0.5 cap)
        if i >= 10:
            recent_pnls = df_trades['net_pnl_pct'].iloc[:i + 1].values / 100.0
            mean_ret = recent_pnls.mean()
            var_ret = recent_pnls.var()
            if var_ret > 0:
                raw = mean_ret / var_ret
                kelly_f = max(0.05, min(raw * 0.5, 0.5))

        eq_fixed_curve.append(equity_fixed)
        eq_compound_curve.append(equity_compound)
        eq_kelly_curve.append(equity_kelly)
        kelly_history.append(kelly_f)

    return (np.array(eq_fixed_curve),
            np.array(eq_compound_curve),
            np.array(eq_kelly_curve),
            np.array(kelly_history))


def compute_drawdown(eq_curve):
    """Compute drawdown series from equity curve (negative = underwater)."""
    peak = np.maximum.accumulate(eq_curve)
    drawdown = (eq_curve - peak) / peak * 100.0
    return drawdown


# ── Formatter ──────────────────────────────────────────────────────────────

def money_formatter(x, pos):
    """
    Format currency ticks. Uses 1 decimal for K range to prevent
    duplicate labels (e.g. $2000 and $2499 would both show as "$2K" with :.0f).
    """
    if abs(x) >= 1_000_000:
        return f'${x / 1_000_000:.1f}M'
    elif abs(x) >= 1_000:
        return f'${x / 1_000:.1f}K'
    return f'${x:.0f}'


# ── Plotting Functions ─────────────────────────────────────────────────────

def plot_equity_curves(eq_fixed, eq_compound, eq_kelly,
                       dd_fixed, dd_compound, dd_kelly,
                       platform_tag, leverage, trades_per_day,
                       filename):
    """Equity curve comparison: Fixed vs Compound vs Kelly."""
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(14, 10), sharex=True,
                                   gridspec_kw={'height_ratios': [2.5, 1]})

    trades_x = np.arange(len(eq_fixed))

    # Equity curves
    ax1.plot(trades_x, eq_fixed, linewidth=1.5, color='steelblue',
             alpha=0.85, label=f'Fixed $1K/trade → ${eq_fixed[-1]:,.0f}')
    ax1.plot(trades_x, eq_compound, linewidth=1.5, color='darkgreen',
             alpha=0.85, label=f'Compound 100% → ${eq_compound[-1]:,.0f}')
    ax1.plot(trades_x, eq_kelly, linewidth=1.5, color='darkorange',
             alpha=0.85, label=f'Kelly Adaptive → ${eq_kelly[-1]:,.0f}')
    ax1.axhline(y=1000, color='gray', linestyle='--', linewidth=1, alpha=0.5)

    ax1.set_ylabel('Equity ($)', fontsize=13)
    ax1.set_title(
        f'Equity Curve: Fixed vs Compound vs Kelly — '
        f'{platform_tag} ({leverage}x) · {trades_per_day:.0f} trades/day',
        fontsize=13, fontweight='bold')
    ax1.legend(loc='upper left', fontsize=10)
    ax1.grid(alpha=0.3)
    ax1.yaxis.set_major_formatter(FuncFormatter(money_formatter))

    # Drawdown curves
    ax2.fill_between(trades_x, 0, dd_fixed, color='steelblue', alpha=0.25,
                     label=f'Fixed (max {dd_fixed.min():.2f}%)')
    ax2.fill_between(trades_x, 0, dd_compound, color='darkgreen', alpha=0.25,
                     label=f'Compound (max {dd_compound.min():.2f}%)')
    ax2.fill_between(trades_x, 0, dd_kelly, color='darkorange', alpha=0.25,
                     label=f'Kelly (max {dd_kelly.min():.2f}%)')
    ax2.axhline(y=0, color='black', linewidth=0.5)

    # Y-axis: go from worst drawdown to +1% headroom
    all_dds = np.concatenate([dd_fixed, dd_compound, dd_kelly])
    worst_dd = all_dds.min()
    ax2.set_ylabel('Drawdown %', fontsize=13)
    ax2.set_xlabel('Trade Number', fontsize=13)
    ax2.set_ylim(worst_dd * 1.15, 1)
    ax2.legend(loc='lower left', fontsize=9)
    ax2.grid(alpha=0.3)

    plt.tight_layout()
    os.makedirs("logs", exist_ok=True)
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_pnl_distribution(df_trades, platform_tag, leverage, filename):
    """PnL per trade distribution histogram + boxplot by exit reason."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16, 6))

    net_pnls = df_trades['net_pnl_pct'].values

    # Histogram
    ax1.hist(net_pnls, bins=80, color='steelblue', edgecolor='white',
             alpha=0.8)
    ax1.axvline(x=0, color='red', linestyle='--', linewidth=1.5, alpha=0.7,
                label='Breakeven')
    ax1.axvline(x=net_pnls.mean(), color='green', linestyle='-', linewidth=2,
                alpha=0.9, label=f'Mean = {net_pnls.mean():.4f}%')
    ax1.axvline(x=np.median(net_pnls), color='orange', linestyle='-',
                linewidth=2, alpha=0.9,
                label=f'Median = {np.median(net_pnls):.4f}%')

    ax1.set_xlabel('Net PnL % per Trade', fontsize=12)
    ax1.set_ylabel('Frequency', fontsize=12)
    ax1.set_title(f'Trade PnL Distribution — {platform_tag} ({leverage}x)',
                  fontsize=13, fontweight='bold')
    ax1.legend(fontsize=10)

    # Boxplot by exit reason
    reasons = sorted(df_trades['reason'].unique())
    data_by_reason = [df_trades[df_trades['reason'] == r]['net_pnl_pct'].values
                      for r in reasons]
    bp = ax2.boxplot(data_by_reason, tick_labels=reasons, patch_artist=True)
    colors_box = plt.cm.Set2(np.linspace(0, 1, max(len(reasons), 1)))
    for patch, color in zip(bp['boxes'], colors_box):
        patch.set_facecolor(color)

    ax2.axhline(y=0, color='red', linestyle='--', linewidth=1, alpha=0.5)
    ax2.set_ylabel('Net PnL %', fontsize=12)
    ax2.set_title(f'PnL by Exit Reason — {platform_tag} ({leverage}x)',
                  fontsize=13, fontweight='bold')
    ax2.tick_params(axis='x', rotation=20)

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_sizing_comparison(eq_fixed, eq_compound, eq_kelly,
                           platform_tag, leverage, filename):
    """
    Bar chart comparing final equity of Fixed / Compound / Kelly
    from actual trade log data.
    """
    fig, ax = plt.subplots(figsize=(10, 6))

    modes = ['Fixed\n$1K/trade', 'Compound\n100% reinvest', 'Kelly\nAdaptive']
    values = [eq_fixed[-1], eq_compound[-1], eq_kelly[-1]]
    colors = ['steelblue', 'darkgreen', 'darkorange']

    bars = ax.bar(modes, values, color=colors, edgecolor='black',
                  linewidth=0.8, width=0.5)

    for bar, val in zip(bars, values):
        mult = val / 1000.0
        if val >= 1_000_000:
            label = f'${val / 1_000_000:.2f}M\n({mult:.1f}x)'
        elif val >= 1_000:
            label = f'${val:,.0f}\n({mult:.1f}x)'
        else:
            label = f'${val:.0f}\n({mult:.2f}x)'
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(),
                label, ha='center', va='bottom', fontsize=10,
                fontweight='bold', color='black')

    max_val = max(values)
    ax.set_ylim(0, max_val * 1.2)
    ax.set_ylabel('Final Equity ($)', fontsize=13)
    ax.set_title(
        f'Sizing Comparison: Fixed vs Compound vs Kelly — '
        f'{platform_tag} ({leverage}x)',
        fontsize=13, fontweight='bold')
    ax.grid(axis='y', alpha=0.3)

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_kelly_fraction_evolution(kelly_history, platform_tag, leverage,
                                  filename):
    """Plot how the Kelly fraction evolves over time."""
    fig, ax = plt.subplots(figsize=(12, 5))

    ax.plot(kelly_history, linewidth=1.5, color='purple', alpha=0.8)
    ax.axhline(y=0.25, color='gray', linestyle='--', linewidth=1, alpha=0.5,
               label='Initial (0.25)')
    ax.axhline(y=kelly_history[-1], color='green', linestyle='-', linewidth=2,
               alpha=0.7, label=f'Final = {kelly_history[-1]:.3f}')

    ax.set_xlabel('Trade Number', fontsize=12)
    ax.set_ylabel('Kelly Fraction', fontsize=12)
    ax.set_title(f'Kelly Fraction Evolution — {platform_tag} ({leverage}x)',
                 fontsize=13, fontweight='bold')
    ax.legend(fontsize=10)
    ax.grid(alpha=0.3)
    ax.set_ylim(0, 0.55)

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_compounding_effect(df_trades, platform_tag, filename):
    """
    Show how compounding multiplies returns at different reinvest fractions:
    0% = Fixed, 25%, 50%, 100% = Full Compound.
    """
    net_pnls = df_trades['net_pnl_pct'].values / 100.0

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16, 6))

    fractions = [0.0, 0.25, 0.5, 1.0]
    colors = ['steelblue', 'orange', 'darkgreen', 'darkred']
    labels = ['Fixed ($1K/trade)', '25% Reinvest', '50% Reinvest',
              '100% Compound']
    final_vals = []

    for frac, color, label in zip(fractions, colors, labels):
        equity = 1000.0
        curve = [equity]
        for r in net_pnls:
            if frac == 0.0:
                equity += r * 1000.0
            else:
                equity += r * frac * equity
            curve.append(equity)
        final_vals.append(equity)
        ax1.plot(np.arange(len(curve)), curve, linewidth=1.5,
                 color=color, alpha=0.85, label=f'{label} → ${equity:,.0f}')

    ax1.set_ylabel('Equity ($, log scale)', fontsize=12)
    ax1.set_xlabel('Trade Number', fontsize=12)
    ax1.set_title(f'Compounding Effect by Reinvestment Fraction — {platform_tag}',
                  fontsize=13, fontweight='bold')
    ax1.set_yscale('log')
    ax1.legend(fontsize=9)
    ax1.grid(alpha=0.3)

    # Bar chart: final equity multiplier
    multipliers = [v / 1000.0 for v in final_vals]
    bars = ax2.bar(range(len(fractions)), multipliers,
                   color=colors, edgecolor='black', linewidth=0.8)

    for bar, val, eq in zip(bars, multipliers, final_vals):
        if val >= 1000:
            label = f'{val / 1000:.1f}Kx\n${eq:,.0f}'
        elif val >= 1:
            label = f'{val:.1f}x\n${eq:,.0f}'
        else:
            label = f'{val:.2f}x\n${eq:,.0f}'
        ax2.text(bar.get_x() + bar.get_width() / 2, bar.get_height(),
                 label, ha='center', va='bottom', fontsize=10,
                 fontweight='bold')

    ax2.set_xticks(range(len(fractions)))
    ax2.set_xticklabels(['0%\nFixed', '25%\nConservative', '50%\nModerate',
                         '100%\nFull Compound'])
    ax2.set_ylabel('Equity Multiplier (from $1K)', fontsize=12)
    ax2.set_title(f'Final Equity by Reinvestment Rate — {platform_tag}',
                  fontsize=13, fontweight='bold')
    ax2.grid(axis='y', alpha=0.3)

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_mae_mfe_scatter(df_trades, platform_tag, leverage, filename):
    """MAE vs MFE scatter plot per trade."""
    fig, ax = plt.subplots(figsize=(10, 8))

    reasons = sorted(df_trades['reason'].unique())
    colors_map = plt.cm.Set1(np.linspace(0, 1, max(len(reasons), 1)))

    for reason, color in zip(reasons, colors_map):
        subset = df_trades[df_trades['reason'] == reason]
        ax.scatter(subset['mae_pct'], subset['mfe_pct'],
                   c=[color], label=reason, alpha=0.5, s=20)

    ax.axhline(y=0, color='gray', linewidth=0.5)
    ax.axvline(x=0, color='gray', linewidth=0.5)
    ax.set_xlabel('Max Adverse Excursion % (MAE)', fontsize=12)
    ax.set_ylabel('Max Favorable Excursion % (MFE)', fontsize=12)
    ax.set_title(f'MAE vs MFE per Trade — {platform_tag} ({leverage}x)',
                 fontsize=13, fontweight='bold')
    ax.legend(fontsize=10)
    ax.grid(alpha=0.3)

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


# ── Summary Dashboard ──────────────────────────────────────────────────────

def plot_equity_dashboard(df_trades,
                          eq_fixed, eq_compound, eq_kelly,
                          dd_fixed, dd_compound, dd_kelly,
                          kelly_history,
                          platform_tag, leverage, trades_per_day,
                          filename):
    """Comprehensive 7-panel dashboard with all three equity curves."""
    fig = plt.figure(figsize=(22, 15))
    gs = gridspec.GridSpec(3, 3, figure=fig, hspace=0.45, wspace=0.35)

    trades_x = np.arange(len(eq_fixed))
    net_pnls = df_trades['net_pnl_pct'].values

    # ── 1. Equity curves (top-left, spans 2 cols) ──
    ax1 = fig.add_subplot(gs[0, :2])
    ax1.plot(trades_x, eq_fixed, linewidth=1.2, color='steelblue',
             alpha=0.85, label=f'Fixed: ${eq_fixed[-1]:,.0f}')
    ax1.plot(trades_x, eq_compound, linewidth=1.2, color='darkgreen',
             alpha=0.85, label=f'Compound: ${eq_compound[-1]:,.0f}')
    ax1.plot(trades_x, eq_kelly, linewidth=1.2, color='darkorange',
             alpha=0.85, label=f'Kelly: ${eq_kelly[-1]:,.0f}')
    ax1.set_title(f'Equity Curves — {platform_tag} ({leverage}x) · '
                  f'{trades_per_day:.0f} trades/day',
                  fontsize=12, fontweight='bold')
    ax1.legend(fontsize=9)
    ax1.grid(alpha=0.3)
    ax1.yaxis.set_major_formatter(FuncFormatter(money_formatter))

    # ── 2. Summary stats (top-right) ──
    ax2 = fig.add_subplot(gs[0, 2])
    ax2.axis('off')

    gross = df_trades['gross_pnl_pct'].sum()
    fees = df_trades['fee_pct'].sum() if 'fee_pct' in df_trades.columns else 0
    net_t = df_trades['net_pnl_pct'].sum()
    n_trades = len(df_trades)
    wins = (df_trades['net_pnl_pct'] > 0).sum()
    wr = wins / n_trades * 100
    avg_hold = df_trades['hold_mins'].mean()

    n_stops = len(df_trades[df_trades['reason'] == 'STOP_LOSS'])
    n_tp = len(df_trades[df_trades['reason'].isin(
        ['TAKE_PROFIT', 'REVERSION_OVERSHOOT'])])

    lines = [
        "STATISTICS",
        "=" * 26,
        f"Total Trades:      {n_trades}",
        f"Trades / Day:      {trades_per_day:.1f}",
        f"Avg Hold (min):    {avg_hold:.1f}",
        f"Win Rate:          {wr:.1f}%",
        f"Gross PnL:         {gross:.2f}%",
        f"Fees:              {fees:.2f}%",
        f"Net PnL:           {net_t:.2f}%",
        f"",
        f"Take-Profit:       {n_tp}",
        f"Stop-Loss:         {n_stops}",
        f"",
        f"Max DD Fixed:      {dd_fixed.min():.2f}%",
        f"Max DD Compound:   {dd_compound.min():.2f}%",
        f"Max DD Kelly:      {dd_kelly.min():.2f}%",
        f"",
        f"Fixed End Eq:      ${eq_fixed[-1]:,.0f}",
        f"Compound End Eq:   ${eq_compound[-1]:,.0f}",
        f"Kelly End Eq:      ${eq_kelly[-1]:,.0f}",
    ]
    y_pos = 0.96
    for line in lines:
        weight = 'bold' if ('===' in line or line == 'STATISTICS') else 'normal'
        ax2.text(0.05, y_pos, line, transform=ax2.transAxes,
                 fontsize=8.5, fontfamily='monospace', fontweight=weight)
        y_pos -= 0.043

    # ── 3. Drawdown (middle-left, spans 2 cols) ──
    ax3 = fig.add_subplot(gs[1, :2])
    ax3.fill_between(trades_x, 0, dd_fixed, color='steelblue', alpha=0.2)
    ax3.plot(trades_x, dd_fixed, linewidth=0.8, color='steelblue', alpha=0.9,
             label='Fixed')
    ax3.fill_between(trades_x, 0, dd_compound, color='darkgreen', alpha=0.2)
    ax3.plot(trades_x, dd_compound, linewidth=0.8, color='darkgreen', alpha=0.9,
             label='Compound')
    ax3.fill_between(trades_x, 0, dd_kelly, color='darkorange', alpha=0.2)
    ax3.plot(trades_x, dd_kelly, linewidth=0.8, color='darkorange', alpha=0.9,
             label='Kelly')
    ax3.axhline(y=0, color='black', linewidth=0.5)
    ax3.set_title('Drawdown', fontsize=12, fontweight='bold')
    ax3.set_ylabel('DD %')
    ax3.legend(fontsize=9)
    ax3.grid(alpha=0.3)
    all_dds = np.concatenate([dd_fixed, dd_compound, dd_kelly])
    ax3.set_ylim(all_dds.min() * 1.1, 1)

    # ── 4. Kelly fraction (middle-right) ──
    ax4 = fig.add_subplot(gs[1, 2])
    ax4.plot(kelly_history, linewidth=1.2, color='purple', alpha=0.8)
    ax4.axhline(y=0.25, color='gray', linestyle='--', alpha=0.5)
    ax4.set_title('Kelly Fraction Evolution', fontsize=11, fontweight='bold')
    ax4.set_ylabel('Kelly f')
    ax4.set_ylim(0, 0.55)
    ax4.grid(alpha=0.3)

    # ── 5. PnL histogram (bottom-left) ──
    ax5 = fig.add_subplot(gs[2, 0])
    ax5.hist(net_pnls, bins=60, color='steelblue', edgecolor='white',
             alpha=0.8)
    ax5.axvline(x=0, color='red', linestyle='--', linewidth=1, alpha=0.5)
    ax5.axvline(x=net_pnls.mean(), color='green', linewidth=1.5, alpha=0.7)
    ax5.set_title('PnL Distribution', fontsize=11, fontweight='bold')
    ax5.set_xlabel('Net PnL %')

    # ── 6. PnL by exit reason boxplot (bottom-center) ──
    ax6 = fig.add_subplot(gs[2, 1])
    reasons_list = sorted(df_trades['reason'].unique())
    data_by_reason = [df_trades[df_trades['reason'] == r]['net_pnl_pct'].values
                      for r in reasons_list]
    bp = ax6.boxplot(data_by_reason, tick_labels=reasons_list, patch_artist=True)
    n_reasons = max(len(reasons_list), 1)
    for patch, color in zip(bp['boxes'],
                            plt.cm.Set2(np.linspace(0, 1, n_reasons))):
        patch.set_facecolor(color)
    ax6.axhline(y=0, color='red', linestyle='--', linewidth=0.5, alpha=0.5)
    ax6.set_title('PnL by Exit Reason', fontsize=11, fontweight='bold')
    ax6.tick_params(axis='x', rotation=15)

    # ── 7. Cumulative PnL % (bottom-right) ──
    ax7 = fig.add_subplot(gs[2, 2])
    cumsum = np.cumsum(net_pnls)
    ax7.fill_between(range(len(cumsum)), 0, cumsum, color='steelblue',
                     alpha=0.4)
    ax7.plot(cumsum, linewidth=1, color='steelblue')
    ax7.axhline(y=0, color='gray', linewidth=0.5)
    ax7.set_title('Cumulative Net PnL %', fontsize=11, fontweight='bold')
    ax7.set_xlabel('Trade #')

    fig.suptitle(f'Equity Dashboard — {platform_tag} ({leverage}x Leverage)',
                 fontsize=15, fontweight='bold', y=1.01)
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


# ── Main ────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Generate equity curve and compounding analysis charts"
    )
    parser.add_argument("--trade-logs", nargs='*', default=None,
                        help="Trade log CSV(s) to visualize")
    parser.add_argument("--paxg-platform", default="Aster")
    parser.add_argument("--xaut-platform", default="Aster")
    parser.add_argument("--leverage", type=float, default=1.0)
    args = parser.parse_args()

    # Find trade logs
    if args.trade_logs:
        log_paths = args.trade_logs
    else:
        platform_tag = f"{args.paxg_platform}_{args.xaut_platform}"
        candidates = sorted(glob.glob(f"logs/trades_{platform_tag}_ez*.csv"))
        if not candidates:
            print("No trade logs found. Run backtester in single-sim mode first.")
            print("  python cointegration/backtester.py --entry-z 0.5 "
                  "--exit-z 0.0 --max-hold 240 --stop-loss-z 8.0")
            sys.exit(1)
        log_paths = [candidates[-1]]
        print(f"Using latest trade log: {log_paths[0]}")

    platform_tag = f"{args.paxg_platform}_{args.xaut_platform}"
    leverage = args.leverage
    out_dir = "logs"

    for log_path in log_paths:
        if not os.path.exists(log_path):
            print(f"WARNING: {log_path} not found, skipping")
            continue

        print(f"\n{'=' * 60}")
        print(f"Processing: {log_path}")
        print(f"{'=' * 60}")

        df_trades = load_trades(log_path)
        n_trades = len(df_trades)
        wr = (df_trades['net_pnl_pct'] > 0).sum() / n_trades * 100

        # Estimate trades per day from entry/exit index range
        if 'entry_idx' in df_trades.columns and 'exit_idx' in df_trades.columns:
            minutes_span = (df_trades['exit_idx'].max() -
                            df_trades['entry_idx'].min())
            days_span = minutes_span / 1440.0
            trades_per_day = n_trades / max(days_span, 1)
        else:
            trades_per_day = n_trades / 60.0  # rough fallback

        print(f"  Trades: {n_trades} | Win Rate: {wr:.1f}% | "
              f"Trades/day: {trades_per_day:.1f}")

        # Detect leverage from trade log column (fallback to CLI arg)
        if 'leverage' in df_trades.columns:
            lev = float(df_trades['leverage'].iloc[0])
        else:
            lev = leverage

        # Compute THREE equity curves
        eq_fixed, eq_compound, eq_kelly, kelly_hist = compute_equity_curves(
            df_trades, position_value=1000.0
        )
        dd_fixed = compute_drawdown(eq_fixed)
        dd_compound = compute_drawdown(eq_compound)
        dd_kelly = compute_drawdown(eq_kelly)

        tag = platform_tag

        print("\n─── Final Equity ───")
        print(f"  Fixed ($1K):    ${eq_fixed[-1]:,.0f}  "
              f"({eq_fixed[-1]/1000:.2f}x)")
        print(f"  Compound (100%): ${eq_compound[-1]:,.0f}  "
              f"({eq_compound[-1]/1000:.2f}x)")
        print(f"  Kelly (adaptive): ${eq_kelly[-1]:,.0f}  "
              f"({eq_kelly[-1]/1000:.2f}x)")

        print("\n─── Generating Charts ──\n")

        plot_equity_dashboard(
            df_trades,
            eq_fixed, eq_compound, eq_kelly,
            dd_fixed, dd_compound, dd_kelly,
            kelly_hist, tag, lev, trades_per_day,
            f"{out_dir}/equity_dashboard_{tag}_{lev}x.png"
        )

        plot_equity_curves(
            eq_fixed, eq_compound, eq_kelly,
            dd_fixed, dd_compound, dd_kelly,
            tag, lev, trades_per_day,
            f"{out_dir}/equity_curves_{tag}_{lev}x.png"
        )

        plot_pnl_distribution(
            df_trades, tag, lev,
            f"{out_dir}/pnl_distribution_{tag}_{lev}x.png"
        )

        if 'mae_pct' in df_trades.columns and 'mfe_pct' in df_trades.columns:
            plot_mae_mfe_scatter(
                df_trades, tag, lev,
                f"{out_dir}/mae_mfe_scatter_{tag}_{lev}x.png"
            )

        plot_compounding_effect(
            df_trades, tag,
            f"{out_dir}/compounding_effect_{tag}.png"
        )

        if len(kelly_hist) > 2:
            plot_kelly_fraction_evolution(
                kelly_hist, tag, lev,
                f"{out_dir}/kelly_fraction_{tag}_{lev}x.png"
            )

        plot_sizing_comparison(
            eq_fixed, eq_compound, eq_kelly,
            tag, lev,
            f"{out_dir}/sizing_comparison_{tag}_{lev}x.png"
        )

    print(f"\nAll charts saved to {out_dir}/")


if __name__ == "__main__":
    main()
