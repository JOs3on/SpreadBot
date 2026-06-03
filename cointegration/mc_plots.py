"""
MC Plots — Phase C Visualization
=================================
Generates charts from Monte Carlo simulation results (ou_simulator.py output):
  1. Worst Excursion distribution histogram
  2. Win Rate heatmap: entry_z × stop_loss_z
  3. Avg Net PnL heatmap: entry_z × stop_loss_z
  4. Stop-Loss Rate heatmap
  5. Expected PnL vs Entry Z (by stop-loss level)
  6. Optimal Stop-Loss selection chart
  7. Per-path profitability vs entry Z

Usage:
  python cointegration/mc_plots.py
  python cointegration/mc_plots.py --mc-file data/monte_carlo_Aster_Aster_20260514_2221.csv
"""

import pandas as pd
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
from matplotlib.colors import LinearSegmentedColormap
import argparse
import glob
import os
import sys


# ── Color maps ──────────────────────────────────────────────────────────────

def green_red_cmap():
    colors = [
        (0.6, 0.0, 0.0),
        (0.9, 0.4, 0.4),
        (0.95, 0.95, 0.95),
        (0.4, 0.8, 0.4),
        (0.0, 0.5, 0.0),
    ]
    return LinearSegmentedColormap.from_list('RdGn', colors, N=256)


def blue_cmap():
    return plt.cm.Blues


# ── Data loading ────────────────────────────────────────────────────────────

def load_mc_data(csv_path):
    df = pd.read_csv(csv_path)
    required = ['entry_z', 'stop_loss_z', 'win_rate', 'avg_net_pnl',
                'stop_rate', 'worst_excursion_z', 'pct_paths_profitable',
                'n_trades', 'n_paths']
    missing = [c for c in required if c not in df.columns]
    if missing:
        print(f"ERROR: Missing columns: {missing}")
        sys.exit(1)
    return df


# ── Plotting functions ──────────────────────────────────────────────────────

def plot_excursion_distribution(df, filename, platform_tag):
    """Histogram of worst excursions across all parameter combos."""
    fig, ax = plt.subplots(figsize=(12, 6))

    # Group excursions by entry_z
    colors = plt.cm.viridis(np.linspace(0.1, 0.9, len(df['entry_z'].unique())))

    for idx, ez in enumerate(sorted(df['entry_z'].unique())):
        subset = df[df['entry_z'] == ez]
        excursions = subset['worst_excursion_z'].values
        ax.bar(ez, excursions.mean(), width=0.3, color=colors[idx],
               alpha=0.8, edgecolor='black', linewidth=0.5,
               label=f'EZ={ez:.1f} (mean={excursions.mean():.2f}Z)')
        # Add range whisker
        ax.errorbar(ez, excursions.mean(),
                    yerr=[[excursions.mean() - excursions.min()],
                          [excursions.max() - excursions.mean()]],
                    fmt='none', ecolor='black', capsize=4, linewidth=1)

    ax.axhline(y=3.0, color='orange', linestyle='--', linewidth=1.5,
               alpha=0.7, label='SL=3.0 (tightest)')
    ax.axhline(y=5.0, color='red', linestyle='--', linewidth=1.5,
               alpha=0.7, label='SL=5.0 (typical)')
    ax.axhline(y=8.0, color='darkred', linestyle='--', linewidth=1.5,
               alpha=0.7, label='SL=8.0 (widest)')

    ax.set_xlabel('Entry Z', fontsize=13)
    ax.set_ylabel('Worst Excursion (Z-units)', fontsize=13)
    ax.set_title(f'Worst Adverse Excursion by Entry Z — {platform_tag}\n'
                 f'(bars = mean, whiskers = min/max across stop-loss levels)',
                 fontsize=14, fontweight='bold')
    ax.legend(loc='upper left', fontsize=10)
    ax.grid(axis='y', alpha=0.3)

    plt.tight_layout()
    os.makedirs("logs", exist_ok=True)
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_win_rate_heatmap(df, filename, platform_tag):
    """Win rate heatmap: entry_z × stop_loss_z."""
    pivot = df.pivot_table(values='win_rate', index='stop_loss_z',
                           columns='entry_z', aggfunc='mean')

    fig, ax = plt.subplots(figsize=(10, 8))
    cmap = green_red_cmap()

    im = ax.imshow(pivot.values, aspect='auto', origin='lower', cmap=cmap,
                   vmin=max(50, pivot.values.min() - 5),
                   vmax=100,
                   extent=[pivot.columns.min(), pivot.columns.max(),
                           pivot.index.min(), pivot.index.max()])

    cbar = plt.colorbar(im, ax=ax, shrink=0.85)
    cbar.set_label('Win Rate %', fontsize=11)

    for i, sl in enumerate(pivot.index):
        for j, ez in enumerate(pivot.columns):
            val = pivot.iloc[i, j]
            if not np.isnan(val):
                color = 'white' if val < 90 else 'black'
                ax.text(ez, sl, f'{val:.1f}%', ha='center', va='center',
                       fontsize=9, color=color, fontweight='bold')

    ax.set_xlabel('Entry Z', fontsize=13)
    ax.set_ylabel('Stop-Loss Z', fontsize=13)
    ax.set_title(f'Win Rate: Entry Z × Stop-Loss Z — {platform_tag}',
                 fontsize=14, fontweight='bold')

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_pnl_heatmap(df, filename, platform_tag):
    """Avg Net PnL per trade heatmap."""
    pivot = df.pivot_table(values='avg_net_pnl', index='stop_loss_z',
                           columns='entry_z', aggfunc='mean')

    fig, ax = plt.subplots(figsize=(10, 8))
    cmap = green_red_cmap()

    im = ax.imshow(pivot.values, aspect='auto', origin='lower', cmap=cmap,
                   extent=[pivot.columns.min(), pivot.columns.max(),
                           pivot.index.min(), pivot.index.max()])

    cbar = plt.colorbar(im, ax=ax, shrink=0.85)
    cbar.set_label('Avg Net PnL per Trade %', fontsize=11)

    for i, sl in enumerate(pivot.index):
        for j, ez in enumerate(pivot.columns):
            val = pivot.iloc[i, j]
            if not np.isnan(val):
                color = 'white' if abs(val) > 0.15 else 'black'
                ax.text(ez, sl, f'{val:.4f}%', ha='center', va='center',
                       fontsize=8, color=color, fontweight='bold')

    ax.set_xlabel('Entry Z', fontsize=13)
    ax.set_ylabel('Stop-Loss Z', fontsize=13)
    ax.set_title(f'Avg Net PnL per Trade: Entry Z × Stop-Loss Z — {platform_tag}',
                 fontsize=14, fontweight='bold')

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_stop_rate_heatmap(df, filename, platform_tag):
    """Stop-loss rate heatmap."""
    pivot = df.pivot_table(values='stop_rate', index='stop_loss_z',
                           columns='entry_z', aggfunc='mean')

    fig, ax = plt.subplots(figsize=(10, 8))
    cmap = plt.cm.Reds

    im = ax.imshow(pivot.values, aspect='auto', origin='lower', cmap=cmap,
                   vmin=0, vmax=max(5, pivot.values.max()),
                   extent=[pivot.columns.min(), pivot.columns.max(),
                           pivot.index.min(), pivot.index.max()])

    cbar = plt.colorbar(im, ax=ax, shrink=0.85)
    cbar.set_label('Stop-Loss Rate %', fontsize=11)

    for i, sl in enumerate(pivot.index):
        for j, ez in enumerate(pivot.columns):
            val = pivot.iloc[i, j]
            if not np.isnan(val):
                color = 'white' if val > 5 else 'black'
                ax.text(ez, sl, f'{val:.1f}%', ha='center', va='center',
                       fontsize=9, color=color, fontweight='bold')

    ax.set_xlabel('Entry Z', fontsize=13)
    ax.set_ylabel('Stop-Loss Z', fontsize=13)
    ax.set_title(f'Stop-Loss Hit Rate: Entry Z × Stop-Loss Z — {platform_tag}',
                 fontsize=14, fontweight='bold')

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_expected_pnl_by_entry(df, filename, platform_tag):
    """Line chart: expected PnL vs entry Z, colored by stop-loss level."""
    fig, ax = plt.subplots(figsize=(12, 7))

    sl_colors = plt.cm.plasma(np.linspace(0.1, 0.9,
                                          len(df['stop_loss_z'].unique())))

    # Also compute total expected PnL per path:
    # avg_net_pnl * (n_trades / n_paths) = total PnL per path
    df_plot = df.copy()
    df_plot['total_path_pnl'] = df_plot['avg_net_pnl'] * \
        (df_plot['n_trades'] / df_plot['n_paths'])

    for idx, sl in enumerate(sorted(df['stop_loss_z'].unique())):
        subset = df_plot[df_plot['stop_loss_z'] == sl].sort_values('entry_z')
        ax.plot(subset['entry_z'], subset['total_path_pnl'],
                'o-', color=sl_colors[idx], linewidth=2, markersize=8,
                label=f'SL={sl:.1f}')

    # Highlight best entry_z for each SL
    for idx, sl in enumerate(sorted(df['stop_loss_z'].unique())):
        subset = df_plot[df_plot['stop_loss_z'] == sl]
        best = subset.loc[subset['total_path_pnl'].idxmax()]
        ax.annotate(f'{best["total_path_pnl"]:.2f}%',
                    (best['entry_z'], best['total_path_pnl']),
                    textcoords="offset points", xytext=(0, 10),
                    ha='center', fontsize=8, color=sl_colors[idx],
                    fontweight='bold')

    ax.set_xlabel('Entry Z', fontsize=13)
    ax.set_ylabel('Total Expected PnL per Path %', fontsize=13)
    ax.set_title(f'Expected Total PnL vs Entry Z — {platform_tag}\n'
                 f'(sum of avg_net_pnl × avg_trades_per_path)',
                 fontsize=14, fontweight='bold')
    ax.legend(loc='upper left', fontsize=10, title='Stop-Loss Z')
    ax.grid(alpha=0.3)

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_optimal_stop_loss(df, filename, platform_tag):
    """For each entry Z, show which stop-loss maximizes PnL, and by how much."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16, 7))

    ez_vals = sorted(df['entry_z'].unique())
    optimal_sl = []
    pnl_gains = []

    for ez in ez_vals:
        subset = df[df['entry_z'] == ez]
        best = subset.loc[subset['avg_net_pnl'].idxmax()]
        worst = subset.loc[subset['avg_net_pnl'].idxmin()]
        optimal_sl.append(best['stop_loss_z'])
        pnl_gains.append(best['avg_net_pnl'])

    # Bar chart: optimal stop-loss per entry Z
    colors = plt.cm.RdYlGn(np.linspace(0.2, 0.8, len(ez_vals)))
    bars = ax1.bar(ez_vals, optimal_sl, width=0.3, color=colors,
                   edgecolor='black', linewidth=0.5)
    for bar, sl in zip(bars, optimal_sl):
        ax1.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.15,
                 f'{sl:.1f}', ha='center', fontsize=11, fontweight='bold')

    ax1.set_xlabel('Entry Z', fontsize=12)
    ax1.set_ylabel('Optimal Stop-Loss Z', fontsize=12)
    ax1.set_title(f'Optimal Stop-Loss by Entry Z — {platform_tag}',
                  fontsize=13, fontweight='bold')
    ax1.set_ylim(0, max(optimal_sl) + 1.5)
    ax1.grid(axis='y', alpha=0.3)

    # Bar chart: max PnL at optimal stop-loss
    bars2 = ax2.bar(ez_vals, pnl_gains, width=0.3, color=colors,
                    edgecolor='black', linewidth=0.5)
    for bar, pnl in zip(bars2, pnl_gains):
        ax2.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.002,
                 f'{pnl:.4f}%', ha='center', fontsize=10, fontweight='bold')

    ax2.set_xlabel('Entry Z', fontsize=12)
    ax2.set_ylabel('Max Avg Net PnL per Trade %', fontsize=12)
    ax2.set_title(f'Best Avg Net PnL at Optimal Stop-Loss — {platform_tag}',
                  fontsize=13, fontweight='bold')
    ax2.grid(axis='y', alpha=0.3)

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_worst_excursion_heatmap(df, filename, platform_tag):
    """Worst excursion heatmap: entry_z × stop_loss_z."""
    pivot = df.pivot_table(values='worst_excursion_z', index='stop_loss_z',
                           columns='entry_z', aggfunc='mean')

    fig, ax = plt.subplots(figsize=(10, 8))
    cmap = plt.cm.RdPu

    im = ax.imshow(pivot.values, aspect='auto', origin='lower', cmap=cmap,
                   vmin=0, vmax=max(5, pivot.values.max()),
                   extent=[pivot.columns.min(), pivot.columns.max(),
                           pivot.index.min(), pivot.index.max()])

    cbar = plt.colorbar(im, ax=ax, shrink=0.85)
    cbar.set_label('Worst Excursion (Z-units)', fontsize=11)

    for i, sl in enumerate(pivot.index):
        for j, ez in enumerate(pivot.columns):
            val = pivot.iloc[i, j]
            if not np.isnan(val):
                color = 'white' if val > 4 else 'black'
                ax.text(ez, sl, f'{val:.2f}Z', ha='center', va='center',
                       fontsize=9, color=color, fontweight='bold')

    ax.set_xlabel('Entry Z', fontsize=13)
    ax.set_ylabel('Stop-Loss Z', fontsize=13)
    ax.set_title(f'Worst Adverse Excursion: Entry Z × Stop-Loss Z — {platform_tag}',
                 fontsize=14, fontweight='bold')

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_pnl_distribution_curve(df, filename, platform_tag):
    """Plot PnL distribution curves for different entry_z values."""
    fig, ax = plt.subplots(figsize=(12, 7))

    # Estimate PnL distribution: use avg_net_pnl and assume normal-ish
    # We don't have individual trade data from MC, so we approximate
    # using the win_rate and stop_rate to show expected PnL ranges.

    ez_vals = sorted(df['entry_z'].unique())
    x = np.arange(len(ez_vals))
    width = 0.15

    # Per entry_z: show avg_net_pnl across all stop-losses
    avg_pnls = []
    for ez in ez_vals:
        subset = df[df['entry_z'] == ez]
        avg_pnls.append(subset['avg_net_pnl'].mean())

    bars = ax.bar(x, avg_pnls, width=0.5, color=plt.cm.viridis(np.linspace(0.1, 0.9, len(ez_vals))),
                  edgecolor='black', linewidth=0.8)

    for bar, pnl in zip(bars, avg_pnls):
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.002,
                f'{pnl:.4f}%', ha='center', fontsize=11, fontweight='bold')

    ax.set_xticks(x)
    ax.set_xticklabels([f'{ez:.1f}' for ez in ez_vals])
    ax.set_xlabel('Entry Z', fontsize=13)
    ax.set_ylabel('Avg Net PnL per Trade %', fontsize=13)
    ax.set_title(f'Average Net PnL by Entry Z — {platform_tag}', fontsize=14,
                 fontweight='bold')
    ax.grid(axis='y', alpha=0.3)

    plt.tight_layout()
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


# ── Summary dashboard ───────────────────────────────────────────────────────

def plot_summary_dashboard(df, platform_tag, out_dir="logs"):
    """Single-page summary with key MC metrics."""
    fig = plt.figure(figsize=(20, 14))
    gs = gridspec.GridSpec(2, 3, figure=fig, hspace=0.35, wspace=0.3)

    # 1. Win Rate heatmap (top-left)
    ax1 = fig.add_subplot(gs[0, 0])
    pivot_wr = df.pivot_table(values='win_rate', index='stop_loss_z',
                              columns='entry_z', aggfunc='mean')
    im1 = ax1.imshow(pivot_wr.values, aspect='auto', origin='lower',
                     cmap=green_red_cmap(), vmin=70, vmax=100,
                     extent=[pivot_wr.columns.min(), pivot_wr.columns.max(),
                             pivot_wr.index.min(), pivot_wr.index.max()])
    for i, sl in enumerate(pivot_wr.index):
        for j, ez in enumerate(pivot_wr.columns):
            val = pivot_wr.iloc[i, j]
            if not np.isnan(val):
                ax1.text(ez, sl, f'{val:.1f}%', ha='center', va='center',
                        fontsize=8, color='white' if val < 90 else 'black',
                        fontweight='bold')
    ax1.set_title('Win Rate %', fontsize=12, fontweight='bold')
    ax1.set_xlabel('Entry Z')
    ax1.set_ylabel('Stop-Loss Z')
    plt.colorbar(im1, ax=ax1, shrink=0.8)

    # 2. Avg Net PnL heatmap (top-center)
    ax2 = fig.add_subplot(gs[0, 1])
    pivot_pnl = df.pivot_table(values='avg_net_pnl', index='stop_loss_z',
                               columns='entry_z', aggfunc='mean')
    im2 = ax2.imshow(pivot_pnl.values, aspect='auto', origin='lower',
                     cmap=green_red_cmap(),
                     extent=[pivot_pnl.columns.min(), pivot_pnl.columns.max(),
                             pivot_pnl.index.min(), pivot_pnl.index.max()])
    for i, sl in enumerate(pivot_pnl.index):
        for j, ez in enumerate(pivot_pnl.columns):
            val = pivot_pnl.iloc[i, j]
            if not np.isnan(val):
                ax2.text(ez, sl, f'{val:.4f}', ha='center', va='center',
                        fontsize=7, color='black', fontweight='bold')
    ax2.set_title('Avg Net PnL % per Trade', fontsize=12, fontweight='bold')
    ax2.set_xlabel('Entry Z')
    ax2.set_ylabel('Stop-Loss Z')
    plt.colorbar(im2, ax=ax2, shrink=0.8)

    # 3. Stop-Loss Rate heatmap (top-right)
    ax3 = fig.add_subplot(gs[0, 2])
    pivot_sr = df.pivot_table(values='stop_rate', index='stop_loss_z',
                              columns='entry_z', aggfunc='mean')
    im3 = ax3.imshow(pivot_sr.values, aspect='auto', origin='lower',
                     cmap=plt.cm.Reds, vmin=0, vmax=max(5, pivot_sr.values.max()),
                     extent=[pivot_sr.columns.min(), pivot_sr.columns.max(),
                             pivot_sr.index.min(), pivot_sr.index.max()])
    for i, sl in enumerate(pivot_sr.index):
        for j, ez in enumerate(pivot_sr.columns):
            val = pivot_sr.iloc[i, j]
            if not np.isnan(val):
                ax3.text(ez, sl, f'{val:.1f}%', ha='center', va='center',
                        fontsize=8, color='white' if val > 5 else 'black',
                        fontweight='bold')
    ax3.set_title('Stop-Loss Hit Rate %', fontsize=12, fontweight='bold')
    ax3.set_xlabel('Entry Z')
    ax3.set_ylabel('Stop-Loss Z')
    plt.colorbar(im3, ax=ax3, shrink=0.8)

    # 4. Expected total PnL vs Entry Z (bottom-left, spans 2)
    ax4 = fig.add_subplot(gs[1, :2])
    df_plot = df.copy()
    df_plot['total_path_pnl'] = df_plot['avg_net_pnl'] * \
        (df_plot['n_trades'] / df_plot['n_paths'])
    sl_colors = plt.cm.plasma(np.linspace(0.1, 0.9,
                                          len(df['stop_loss_z'].unique())))
    for idx, sl in enumerate(sorted(df['stop_loss_z'].unique())):
        subset = df_plot[df_plot['stop_loss_z'] == sl].sort_values('entry_z')
        ax4.plot(subset['entry_z'], subset['total_path_pnl'],
                'o-', color=sl_colors[idx], linewidth=2, markersize=7,
                label=f'SL={sl:.1f}')
    ax4.set_title('Expected Total PnL per Path vs Entry Z', fontsize=12,
                  fontweight='bold')
    ax4.set_xlabel('Entry Z')
    ax4.set_ylabel('Total Expected PnL %')
    ax4.legend(loc='upper left', fontsize=9, title='Stop-Loss Z')
    ax4.grid(alpha=0.3)

    # 5. Best config summary (bottom-right)
    ax5 = fig.add_subplot(gs[1, 2])
    ax5.axis('off')

    df_plot2 = df.copy()
    df_plot2['total_path_pnl'] = df_plot2['avg_net_pnl'] * \
        (df_plot2['n_trades'] / df_plot2['n_paths'])

    best = df_plot2.loc[df_plot2['total_path_pnl'].idxmax()]

    summary_lines = [
        "BEST CONFIG (Max Expected PnL)",
        "=" * 35,
        f"Entry Z:          {best['entry_z']:.1f}",
        f"Stop-Loss Z:      {best['stop_loss_z']:.1f}",
        f"",
        f"Win Rate:         {best['win_rate']:.1f}%",
        f"Stop-Loss Rate:   {best['stop_rate']:.1f}%",
        f"Worst Excursion:  {best['worst_excursion_z']:.2f}Z",
        f"Avg Net PnL:      {best['avg_net_pnl']:.5f}%",
        f"Total Exp PnL:    {best['total_path_pnl']:.2f}%",
        f"",
        f"Paths Profitable: {best['pct_paths_profitable']:.0f}%",
        f"Trades per Path:  {best['n_trades']/best['n_paths']:.0f}",
    ]

    y_pos = 0.95
    for line in summary_lines:
        ax5.text(0.05, y_pos, line, transform=ax5.transAxes,
                fontsize=10, fontfamily='monospace',
                fontweight='bold' if 'BEST' in line or '===' in line else 'normal')
        y_pos -= 0.065

    fig.suptitle(f'Monte Carlo Simulation Dashboard — {platform_tag}',
                 fontsize=16, fontweight='bold', y=1.01)

    filename = f"{out_dir}/mc_dashboard_{platform_tag}.png"
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


# ── Main ────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Generate visualization charts from Monte Carlo simulation results"
    )
    parser.add_argument("--mc-file", default=None,
                        help="Path to MC results CSV (auto-detects latest if omitted)")
    parser.add_argument("--paxg-platform", default="Aster")
    parser.add_argument("--xaut-platform", default="Aster")
    args = parser.parse_args()

    # Find MC results file
    if args.mc_file:
        mc_path = args.mc_file
        platform_tag = os.path.splitext(os.path.basename(mc_path))[0] \
            .replace("monte_carlo_", "")
    else:
        platform_tag = f"{args.paxg_platform}_{args.xaut_platform}"
        candidates = sorted(glob.glob(f"data/monte_carlo_{platform_tag}*.csv"))
        if not candidates:
            print("No MC results found. Run ou_simulator.py first.")
            print("  python cointegration/ou_simulator.py")
            sys.exit(1)
        mc_path = candidates[-1]
        if len(candidates) > 1:
            print(f"Found {len(candidates)} MC files. Using latest: {mc_path}")

    print(f"Loading MC results: {mc_path}")
    df = load_mc_data(mc_path)
    print(f"Loaded {len(df)} parameter combinations "
          f"({df['entry_z'].nunique()} ez × {df['stop_loss_z'].nunique()} sl)")

    # Generate all plots
    out_dir = "logs"
    os.makedirs(out_dir, exist_ok=True)

    print("\n─── Generating MC Visualization Charts ───\n")

    plot_summary_dashboard(df, platform_tag, out_dir)
    plot_excursion_distribution(df, f"{out_dir}/mc_excursions_{platform_tag}.png", platform_tag)
    plot_win_rate_heatmap(df, f"{out_dir}/mc_winrate_heatmap_{platform_tag}.png", platform_tag)
    plot_pnl_heatmap(df, f"{out_dir}/mc_pnl_heatmap_{platform_tag}.png", platform_tag)
    plot_stop_rate_heatmap(df, f"{out_dir}/mc_stoprate_heatmap_{platform_tag}.png", platform_tag)
    plot_expected_pnl_by_entry(df, f"{out_dir}/mc_expected_pnl_{platform_tag}.png", platform_tag)
    plot_optimal_stop_loss(df, f"{out_dir}/mc_optimal_sl_{platform_tag}.png", platform_tag)
    plot_worst_excursion_heatmap(df, f"{out_dir}/mc_worst_excursion_{platform_tag}.png", platform_tag)
    plot_pnl_distribution_curve(df, f"{out_dir}/mc_pnl_by_entry_{platform_tag}.png", platform_tag)

    print(f"\nAll charts saved to {out_dir}/")

    # Print key stats
    df_plot = df.copy()
    df_plot['total_path_pnl'] = df_plot['avg_net_pnl'] * \
        (df_plot['n_trades'] / df_plot['n_paths'])
    best = df_plot.loc[df_plot['total_path_pnl'].idxmax()]

    print(f"\n{'='*60}")
    print(f"MC Dashboard Summary — {platform_tag}")
    print(f"{'='*60}")
    print(f"Best Config: EZ={best['entry_z']:.1f}, SL={best['stop_loss_z']:.1f}")
    print(f"  Win Rate: {best['win_rate']:.1f}%")
    print(f"  Stop-Loss Rate: {best['stop_rate']:.1f}%")
    print(f"  Avg Net PnL/trade: {best['avg_net_pnl']:.5f}%")
    print(f"  Total Expected PnL: {best['total_path_pnl']:.2f}%")
    print(f"  Worst Excursion: {best['worst_excursion_z']:.2f}Z")
    print(f"  Paths Profitable: {best['pct_paths_profitable']:.0f}%")


if __name__ == "__main__":
    main()
