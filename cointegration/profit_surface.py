"""
SpreadBot Profit Surface Visualizer — Phase B

Generates 2D heatmaps and 3D surfaces of the parameter space:
  - entry_z × exit_z colored by PnL or Sharpe (sliced by max_hold)
  - entry_z × max_hold colored by PnL (sliced by exit_z)
  - entry_z × stop_loss_z colored by PnL
  - 3D surface: entry_z × exit_z × PnL

Also overlays a "robustness" mask: parameter combos where all 4 adjacent
neighbors are also profitable (indicates a stable plateau, not a lucky peak).

Usage:
  python cointegration/profit_surface.py
  python cointegration/profit_surface.py --paxg-platform dYdX --xaut-platform Aster
  python cointegration/profit_surface.py --grid-file data/grid_results_Aster_Aster.csv
"""

import pandas as pd
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap
from mpl_toolkits.mplot3d import Axes3D
import argparse
import glob
import os
import sys


# ── Color maps ──────────────────────────────────────────────────────────────

def green_red_cmap():
    """Custom diverging colormap: deep red → white → deep green."""
    colors = [
        (0.6, 0.0, 0.0),   # dark red (bad)
        (0.9, 0.4, 0.4),   # light red
        (0.95, 0.95, 0.95), # white (neutral)
        (0.4, 0.8, 0.4),   # light green
        (0.0, 0.5, 0.0),   # dark green (good)
    ]
    return LinearSegmentedColormap.from_list('RdGn', colors, N=256)


# ── Data preparation ────────────────────────────────────────────────────────

def pivot_grid(df, x_col, y_col, z_col, slice_col=None, slice_val=None):
    """Pivot grid results to a matrix for heatmap/surface plotting."""
    if slice_col and slice_val:
        subset = df[df[slice_col] == slice_val].copy()
        if subset.empty:
            return None, None, None
    else:
        # Aggregate: take mean z for each (x,y) combo
        subset = df.groupby([x_col, y_col])[z_col].mean().reset_index()

    pivot = subset.pivot_table(values=z_col, index=y_col, columns=x_col, aggfunc='mean')
    if pivot.empty or pivot.shape[0] < 2 or pivot.shape[1] < 2:
        return None, None, None

    X_vals = pivot.columns.values.astype(float)
    Y_vals = pivot.index.values.astype(float)
    Z_vals = pivot.values

    # Ensure Z_vals is a proper 2D array (not a scalar or 1D)
    if not isinstance(Z_vals, np.ndarray) or Z_vals.ndim < 2:
        return None, None, None

    return X_vals, Y_vals, Z_vals


def compute_robustness_mask(df, x_col, y_col, z_col):
    """
    A parameter combo is "robust" if all 4 cardinal neighbors (up/down/left/right
    in the grid) are also profitable (z_col > 0).
    """
    pivot = df.pivot_table(values=z_col, index=y_col, columns=x_col, aggfunc='mean')
    mask = pd.DataFrame(False, index=pivot.index, columns=pivot.columns, dtype=bool)

    rows = pivot.index.tolist()
    cols = pivot.columns.tolist()

    for i, y in enumerate(rows):
        for j, x in enumerate(cols):
            val = pivot.loc[y, x]
            if pd.isna(val) or val <= 0:
                continue
            # Check 4 neighbors
            neighbors_ok = True
            if i > 0:
                n = pivot.loc[rows[i-1], x]
                if pd.isna(n) or n <= 0:
                    neighbors_ok = False
            if i < len(rows) - 1:
                n = pivot.loc[rows[i+1], x]
                if pd.isna(n) or n <= 0:
                    neighbors_ok = False
            if j > 0:
                n = pivot.loc[y, cols[j-1]]
                if pd.isna(n) or n <= 0:
                    neighbors_ok = False
            if j < len(cols) - 1:
                n = pivot.loc[y, cols[j+1]]
                if pd.isna(n) or n <= 0:
                    neighbors_ok = False
            mask.loc[y, x] = neighbors_ok

    return mask


# ── Plotting ────────────────────────────────────────────────────────────────

def plot_2d_heatmap(X, Y, Z, xlabel, ylabel, title, filename, robust_mask=None,
                    fmt='.1f', cmap=None, center=None):
    """Generic 2D heatmap with optional robustness mask overlay."""
    if cmap is None:
        cmap = green_red_cmap()

    fig, ax = plt.subplots(figsize=(10, 8))

    # Determine vmin/vmax for diverging
    vmin = np.nanmin(Z)
    vmax = np.nanmax(Z)
    if center is not None:
        abs_max = max(abs(vmin), abs(vmax))
        vmin, vmax = -abs_max, abs_max

    im = ax.imshow(Z, aspect='auto', origin='lower', cmap=cmap,
                   extent=[X[0], X[-1], Y[0], Y[-1]],
                   vmin=vmin, vmax=vmax)

    cbar = plt.colorbar(im, ax=ax, shrink=0.85)
    cbar.set_label('Net PnL %' if 'PnL' in title else 'Sharpe Ratio', fontsize=11)

    # Annotate cells
    for i, y in enumerate(Y):
        for j, x in enumerate(X):
            val = Z[i, j]
            if not np.isnan(val):
                color = 'white' if abs(val) > (vmax * 0.5 if vmax > 0 else 0.5) else 'black'
                ax.text(x, y, f'{val:{fmt}}', ha='center', va='center',
                       fontsize=7, color=color, fontweight='bold')

    # Robustness overlay
    if robust_mask is not None:
        for i, y in enumerate(Y):
            for j, x in enumerate(X):
                if i < robust_mask.shape[0] and j < robust_mask.shape[1]:
                    if robust_mask.iloc[i, j]:
                        ax.plot(x, y, marker='s', markersize=14,
                               markerfacecolor='none', markeredgecolor='black',
                               markeredgewidth=2.5)

    ax.set_xlabel(xlabel, fontsize=12)
    ax.set_ylabel(ylabel, fontsize=12)
    ax.set_title(title, fontsize=14, fontweight='bold')
    ax.set_xticks(X)
    ax.set_yticks(Y)

    plt.tight_layout()
    os.makedirs("logs", exist_ok=True)
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_3d_surface(X, Y, Z, xlabel, ylabel, zlabel, title, filename):
    """3D surface plot."""
    fig = plt.figure(figsize=(12, 9))
    ax = fig.add_subplot(111, projection='3d')

    X_grid, Y_grid = np.meshgrid(X, Y)
    surf = ax.plot_surface(X_grid, Y_grid, Z, cmap='viridis',
                           edgecolor='none', alpha=0.9, antialiased=True)

    ax.set_xlabel(xlabel, fontsize=11, labelpad=10)
    ax.set_ylabel(ylabel, fontsize=11, labelpad=10)
    ax.set_zlabel(zlabel, fontsize=11, labelpad=10)
    ax.set_title(title, fontsize=14, fontweight='bold', pad=20)

    # View angle
    ax.view_init(elev=30, azim=225)

    cbar = fig.colorbar(surf, ax=ax, shrink=0.5, aspect=10, pad=0.1)
    cbar.set_label(zlabel, fontsize=10)

    plt.tight_layout()
    os.makedirs("logs", exist_ok=True)
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


def plot_slice_grid(X, Y, Z_dict, xlabel, ylabel, zlabel, slice_name,
                    title_prefix, filename, ncols=2):
    """Plot multiple heatmap slices in a grid layout."""
    n_slices = len(Z_dict)
    nrows = (n_slices + ncols - 1) // ncols

    fig, axes = plt.subplots(nrows, ncols, figsize=(6 * ncols, 5 * nrows))
    if nrows * ncols == 1:
        axes = np.array([[axes]])
    axes = np.atleast_2d(axes)

    global_vmax = max(np.nanmax(z) for z in Z_dict.values())
    global_vmin = min(np.nanmin(z) for z in Z_dict.values())
    abs_max = max(abs(global_vmin), abs(global_vmax))
    global_vmin, global_vmax = -abs_max, abs_max

    cmap = green_red_cmap()

    for idx, (slice_val, Z) in enumerate(Z_dict.items()):
        row, col = divmod(idx, ncols)
        ax = axes[row][col]

        im = ax.imshow(Z, aspect='auto', origin='lower', cmap=cmap,
                       extent=[X[0], X[-1], Y[0], Y[-1]],
                       vmin=global_vmin, vmax=global_vmax)

        for i, y in enumerate(Y):
            for j, x in enumerate(X):
                val = Z[i, j]
                if not np.isnan(val):
                    color = 'white' if abs(val) > abs_max * 0.5 else 'black'
                    ax.text(x, y, f'{val:.1f}', ha='center', va='center',
                           fontsize=6, color=color, fontweight='bold')

        ax.set_title(f"{slice_name}={slice_val}", fontsize=11, fontweight='bold')
        ax.set_xlabel(xlabel if row == nrows - 1 else '', fontsize=9)
        ax.set_ylabel(ylabel if col == 0 else '', fontsize=9)

    # Hide unused subplots
    for idx in range(n_slices, nrows * ncols):
        row, col = divmod(idx, ncols)
        axes[row][col].set_visible(False)

    fig.suptitle(f"{title_prefix}", fontsize=15, fontweight='bold', y=1.01)
    fig.subplots_adjust(right=0.92)
    cbar_ax = fig.add_axes([0.94, 0.15, 0.02, 0.7])
    cbar = fig.colorbar(im, cax=cbar_ax)
    cbar.set_label(zlabel, fontsize=10)

    os.makedirs("logs", exist_ok=True)
    fig.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"  Saved: {filename}")


# ── Main ────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Generate profit surface visualizations from grid search results"
    )
    parser.add_argument("--grid-file", default=None,
                        help="Path to grid results CSV (auto-detects if omitted)")
    parser.add_argument("--paxg-platform", default="Aster",
                        choices=["Hyperliquid", "Aster", "dYdX"])
    parser.add_argument("--xaut-platform", default="Aster",
                        choices=["Hyperliquid", "Aster", "dYdX"])
    args = parser.parse_args()

    # ── Find grid results ────────────────────────────────────────────────
    if args.grid_file:
        grid_path = args.grid_file
        platform_tag = os.path.splitext(os.path.basename(grid_path))[0] \
            .replace("grid_results_", "")
    else:
        platform_tag = f"{args.paxg_platform}_{args.xaut_platform}"
        candidates = sorted(glob.glob(f"data/grid_results_{platform_tag}*.csv"))
        if not candidates:
            candidates = sorted(glob.glob("data/grid_results_*.csv"))
        if not candidates:
            print("No grid results found. Run backtester.py first to generate "
                  "grid results CSV.")
            print("  python cointegration/backtester.py")
            sys.exit(1)
        grid_path = candidates[-1]
        if len(candidates) > 1:
            print(f"Found {len(candidates)} grid files. Using latest: {grid_path}")

    print(f"Loading grid results: {grid_path}")
    df = pd.read_csv(grid_path)

    required_cols = ['entry_z', 'exit_z', 'max_hold_min', 'stop_loss_z',
                     'total_pnl_pct', 'sharpe', 'total_trades', 'win_rate']
    missing = [c for c in required_cols if c not in df.columns]
    if missing:
        print(f"ERROR: Grid file missing columns: {missing}")
        sys.exit(1)

    print(f"Loaded {len(df)} parameter combinations")

    # ── Ensure numeric, unique grid axis values ──────────────────────────
    entry_z_vals = sorted(df['entry_z'].unique())
    exit_z_vals = sorted(df['exit_z'].unique())
    hold_vals = sorted(df['max_hold_min'].unique())
    stop_vals = sorted(df['stop_loss_z'].unique())

    print(f"\nAxes: entry_z={entry_z_vals}, exit_z={exit_z_vals}, "
          f"hold={hold_vals}, stop_loss={stop_vals}")

    cmap = green_red_cmap()

    # ── 1. Entry Z vs Exit Z heatmaps (one per max_hold slice) ──────────
    print("\n─── Generating Entry Z × Exit Z heatmaps (by Max Hold) ───")

    pnl_by_hold = {}
    shap_by_hold = {}
    for mh in hold_vals:
        X, Y, Z_pnl = pivot_grid(df, 'entry_z', 'exit_z', 'total_pnl_pct',
                                  'max_hold_min', mh)
        X2, Y2, Z_sh = pivot_grid(df, 'entry_z', 'exit_z', 'sharpe',
                                   'max_hold_min', mh)
        if X is not None:
            pnl_by_hold[mh] = Z_pnl
            shap_by_hold[mh] = Z_sh

    # PnL slices
    if pnl_by_hold:
        # Use first slice's X,Y (should be same for all)
        first_hold = list(pnl_by_hold.keys())[0]
        X_ref, Y_ref, _ = pivot_grid(df, 'entry_z', 'exit_z', 'total_pnl_pct',
                                       'max_hold_min', first_hold)

        plot_slice_grid(
            X_ref, Y_ref, pnl_by_hold,
            'Entry Z', 'Exit Z', 'Net PnL %',
            'Max Hold (min)',
            f'Net PnL % by Entry Z × Exit Z — {platform_tag}',
            f"logs/surface_ez_xz_pnl_{platform_tag}.png",
            ncols=2
        )

        # Sharpe slices
        plot_slice_grid(
            X_ref, Y_ref, shap_by_hold,
            'Entry Z', 'Exit Z', 'Sharpe',
            'Max Hold (min)',
            f'Sharpe Ratio by Entry Z × Exit Z — {platform_tag}',
            f"logs/surface_ez_xz_sharpe_{platform_tag}.png",
            ncols=2
        )

    # ── 2. Entry Z vs Max Hold heatmaps (one per exit_z slice) ──────────
    print("\n─── Generating Entry Z × Max Hold heatmaps (by Exit Z) ───")

    pnl_by_ez = {}
    for xz in exit_z_vals:
        X, Y, Z_pnl = pivot_grid(df, 'entry_z', 'max_hold_min', 'total_pnl_pct',
                                  'exit_z', xz)
        if X is not None:
            pnl_by_ez[f"Exit Z={xz}"] = Z_pnl

    if pnl_by_ez:
        # Recompute reference X,Y for this axis orientation
        first_ez = exit_z_vals[0]
        X_ref2, Y_ref2, _ = pivot_grid(df, 'entry_z', 'max_hold_min',
                                        'total_pnl_pct', 'exit_z', first_ez)

        plot_slice_grid(
            X_ref2, Y_ref2, pnl_by_ez,
            'Entry Z', 'Max Hold (min)', 'Net PnL %',
            'Exit Z',
            f'Net PnL % by Entry Z × Max Hold — {platform_tag}',
            f"logs/surface_ez_mh_pnl_{platform_tag}.png",
            ncols=2
        )

    # ── 3. Entry Z vs Stop Loss Z heatmaps ──────────────────────────────
    print("\n─── Generating Entry Z × Stop Loss Z heatmaps ───")

    # Aggregate across exit_z and max_hold
    X_sl, Y_sl, Z_sl_pnl = pivot_grid(df, 'entry_z', 'stop_loss_z', 'total_pnl_pct')
    X_sl2, Y_sl2, Z_sl_sh = pivot_grid(df, 'entry_z', 'stop_loss_z', 'sharpe')

    if X_sl is not None and Z_sl_pnl is not None and Z_sl_pnl.ndim >= 2:
        plot_2d_heatmap(
            X_sl, Y_sl, Z_sl_pnl,
            'Entry Z', 'Stop Loss Z',
            f'Net PnL by Entry Z × Stop Loss Z — {platform_tag}',
            filename=f"logs/heatmap_ez_sl_pnl_{platform_tag}.png",
            fmt='.1f'
        )

    # ── 4. Robustness overlay ────────────────────────────────────────────
    print("\n─── Generating Robustness Overlay ───")

    # Best max_hold for robustness analysis (aggregate over stop_loss)
    best_mh = df.groupby('max_hold_min')['sharpe'].mean().idxmax()
    # Use raw grid filtered to best max_hold (not pivoted) for robustness
    df_best_mh = df[df['max_hold_min'] == best_mh]

    # Compute robustness on the filtered subset (all stop_loss combos present)
    robust_mask = compute_robustness_mask(df_best_mh, 'entry_z', 'exit_z', 'total_pnl_pct')

    X_rob, Y_rob, Z_rob = pivot_grid(df_best_mh, 'entry_z', 'exit_z',
                                       'total_pnl_pct', 'max_hold_min', best_mh)

    if X_rob is not None:
        robust_count = robust_mask.values.sum()
        total_valid = robust_mask.size - np.isnan(Z_rob).sum()
        plot_2d_heatmap(
            X_rob, Y_rob, Z_rob,
            'Entry Z', 'Exit Z',
            f'Robustness: Entry Z × Exit Z (Max Hold={best_mh}min) — {platform_tag}',
            filename=f"logs/heatmap_robustness_{platform_tag}.png",
            robust_mask=robust_mask, fmt='.1f'
        )
        print(f"  Robust parameter combos: {int(robust_count)} / "
              f"{int(total_valid)}  "
              f"({int(robust_count)/max(1,total_valid)*100:.0f}%)")

    # ── 5. 3D Surfaces ──────────────────────────────────────────────────
    print("\n─── Generating 3D Surfaces ───")

    # Aggregate across max_hold and stop_loss for clean surface
    best_sl = df.groupby('stop_loss_z')['sharpe'].mean().idxmax()
    df_3d = df[(df['max_hold_min'] == best_mh) & (df['stop_loss_z'] == best_sl)]

    X_3d, Y_3d, Z_3d_pnl = pivot_grid(df_3d, 'entry_z', 'exit_z', 'total_pnl_pct')

    if X_3d is not None and len(X_3d) >= 3 and len(Y_3d) >= 3:
        plot_3d_surface(
            X_3d, Y_3d, Z_3d_pnl,
            'Entry Z', 'Exit Z', 'Net PnL %',
            f'PnL Surface — Entry Z × Exit Z (Max Hold={best_mh}m, Stop Loss={best_sl}z)',
            f"logs/surface_3d_pnl_{platform_tag}.png"
        )

        X_3d2, Y_3d2, Z_3d_sh = pivot_grid(df_3d, 'entry_z', 'exit_z', 'sharpe')
        plot_3d_surface(
            X_3d2, Y_3d2, Z_3d_sh,
            'Entry Z', 'Exit Z', 'Sharpe Ratio',
            f'Sharpe Surface — Entry Z × Exit Z (Max Hold={best_mh}m, Stop Loss={best_sl}z)',
            f"logs/surface_3d_sharpe_{platform_tag}.png"
        )

    # ── 6. Summary stats ─────────────────────────────────────────────────
    print(f"\n─── Summary Statistics ───")
    print(f"Total combos: {len(df)}")
    print(f"Profitable combos: {len(df[df['total_pnl_pct'] > 0])} "
          f"({len(df[df['total_pnl_pct'] > 0])/len(df)*100:.1f}%)")
    print(f"Max Net PnL: {df['total_pnl_pct'].max():.2f}%")
    print(f"Max Sharpe: {df['sharpe'].max():.2f}")
    print(f"Median Win Rate: {df['win_rate'].median():.1f}%")

    # Top stable combos
    best_5 = df.nlargest(5, 'sharpe')
    print(f"\nTop 5 by Sharpe:")
    cols = ['entry_z', 'exit_z', 'max_hold_min', 'stop_loss_z',
            'total_trades', 'win_rate', 'total_pnl_pct', 'sharpe',
            'max_drawdown_pct']
    print(best_5[cols].to_string(index=False))


if __name__ == "__main__":
    main()
