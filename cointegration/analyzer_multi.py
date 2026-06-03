import pandas as pd
import numpy as np
import statsmodels.api as sm
from statsmodels.tsa.stattools import adfuller
import os
import glob
import itertools

def find_latest_file(platform, asset):
    """Find the most recent data file for a platform/asset pair."""
    candidates = sorted(glob.glob(f"data/{platform}_{asset}_1m_*.csv"))
    return candidates[-1] if candidates else None

def load_series(filepath):
    """Load a single price series from a CSV file, returning a Series with datetime index."""
    df = pd.read_csv(filepath, index_col='datetime', parse_dates=True)
    col = 'close' if 'close' in df.columns else 'c'
    return df[col].astype(float)

def evaluate_pair(paxg_file, xaut_file):
    if paxg_file is None or xaut_file is None:
        return None
    if not os.path.exists(paxg_file) or not os.path.exists(xaut_file):
        return None

    paxg_series = load_series(paxg_file)
    xaut_series = load_series(xaut_file)

    # Inner join on timestamps — critical for cross-exchange pairs
    df = pd.DataFrame({'PAXG': paxg_series, 'XAUT': xaut_series}).dropna()
    
    if len(df) < 100:
        return None

    # Log-transform prices
    df['log_PAXG'] = np.log(df['PAXG'])
    df['log_XAUT'] = np.log(df['XAUT'])

    # Cointegration test using Engle-Granger
    X = sm.add_constant(df['log_XAUT'])
    y = df['log_PAXG']

    model = sm.OLS(y, X).fit()
    alpha = model.params.get('const', 0)
    beta = model.params.get('log_XAUT', 0)

    # Calculate Spread
    df['spread'] = df['log_PAXG'] - beta * df['log_XAUT'] - alpha

    # Test for stationarity on the spread using Augmented Dickey-Fuller
    adf_result = adfuller(df['spread'].dropna(), autolag='AIC')

    p_value = adf_result[1]
    is_coint = p_value < 0.05

    return {
        'Points': len(df),
        'Alpha': alpha,
        'Beta': beta,
        'ADF_Stat': adf_result[0],
        'p_value': p_value,
        'Cointegrated': is_coint
    }

def main():
    platforms = ["Hyperliquid", "Aster", "dYdX"]

    print(f"{'PAXG Platform':<15} {'XAUT Platform':<15} {'Beta':<10} {'p-value':<12} {'Cointegrated?':<12} {'Points':<8}")
    print("-" * 80)

    results = []

    for pax_plat, xaut_plat in itertools.product(platforms, platforms):
        paxg_file = find_latest_file(pax_plat, "PAXG")
        xaut_file = find_latest_file(xaut_plat, "XAUT")

        if paxg_file is None or xaut_file is None:
            print(f"{pax_plat:<15} {xaut_plat:<15} {'Data files not found':<45}")
            continue

        label = f"{pax_plat}/{xaut_plat}"
        res = evaluate_pair(paxg_file, xaut_file)

        if res:
            coint_str = "Yes" if res['Cointegrated'] else "No"
            print(f"{pax_plat:<15} {xaut_plat:<15} {res['Beta']:<10.4f} {res['p_value']:<12.2e} {coint_str:<12} {res['Points']:<8}")
            if res['Cointegrated']:
                results.append((label, res, paxg_file, xaut_file))
        else:
            print(f"{pax_plat:<15} {xaut_plat:<15} {'Insufficient data':<45}")

    # Print summary of cointegrated pairs
    print(f"\n=== Summary ===")
    coint_pairs = [r for r in results if r[1]['Cointegrated']]
    print(f"Cointegrated pairs: {len(coint_pairs)}/{len(platforms)**2}")
    print(f"\nBest pairs by data volume:")
    for label, res, _, _ in sorted(coint_pairs, key=lambda x: -x[1]['Points']):
        print(f"  {label}: {res['Points']} points, β={res['Beta']:.4f}, p={res['p_value']:.2e}")

    print(f"\nBest pairs by significance:")
    for label, res, _, _ in sorted(coint_pairs, key=lambda x: x[1]['p_value']):
        print(f"  {label}: p={res['p_value']:.2e}, β={res['Beta']:.4f}, {res['Points']} points")

if __name__ == "__main__":
    main()
