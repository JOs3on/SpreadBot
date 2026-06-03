import pandas as pd
import numpy as np
import statsmodels.api as sm
from statsmodels.tsa.stattools import adfuller
import matplotlib.pyplot as plt
import os

def load_data(paxg_path=None, xaut_path=None, platform_paxg="Hyperliquid", platform_xaut="Hyperliquid"):
    """Load PAXG and XAUT data. Auto-discovers the latest data files if paths not given."""
    import glob

    if paxg_path is None:
        candidates = sorted(glob.glob(f"data/{platform_paxg}_PAXG_1m_*.csv"))
        if not candidates:
            print(f"No PAXG data found matching 'data/{platform_paxg}_PAXG_1m_*.csv'. Run data_fetcher.py first.")
            return None
        paxg_path = candidates[-1]

    if xaut_path is None:
        candidates = sorted(glob.glob(f"data/{platform_xaut}_XAUT_1m_*.csv"))
        if not candidates:
            print(f"No XAUT data found matching 'data/{platform_xaut}_XAUT_1m_*.csv'. Run data_fetcher.py first.")
            return None
        xaut_path = candidates[-1]

    print(f"Loading PAXG from: {paxg_path}")
    print(f"Loading XAUT from: {xaut_path}")

    paxg = pd.read_csv(paxg_path, index_col='datetime', parse_dates=True)
    xaut = pd.read_csv(xaut_path, index_col='datetime', parse_dates=True)
    
    # Handle both 'close' and 'c' column names for backward compatibility
    paxg_col = 'close' if 'close' in paxg.columns else 'c'
    xaut_col = 'close' if 'close' in xaut.columns else 'c'

    df = pd.DataFrame({
        'PAXG': paxg[paxg_col],
        'XAUT': xaut[xaut_col]
    })
    
    # Forward-fill any missing minutes to ensure continuity, then drop remaining NaNs at the start
    df.ffill(inplace=True)
    df.dropna(inplace=True)
    
    return df

def run_analysis(df):
    print(f"Data shape after alignment: {df.shape}")
    
    # Log-transform prices
    df['log_PAXG'] = np.log(df['PAXG'])
    df['log_XAUT'] = np.log(df['XAUT'])
    
    # Cointegration test using Engle-Granger
    X = sm.add_constant(df['log_XAUT'])
    y = df['log_PAXG']
    
    print(f"X columns: {list(X.columns)}")
    print(f"X shape: {X.shape}")
    
    model = sm.OLS(y, X).fit()
    print("--- OLS Regression Results ---")
    print(model.summary().tables[1])
    
    print(f"Params index: {list(model.params.index)}")
    print(f"Params values: {model.params.values}")
    
    # Robust extraction: use position-based access
    alpha = model.params.iloc[0]
    beta = model.params.iloc[1]
    
    print(f"\nEstimated Cointegration Vector: PAXG - {beta:.4f} * XAUT - {alpha:.4f} = Spread")
    
    # Calculate Spread (which is the residuals of the regression)
    df['spread'] = df['log_PAXG'] - beta * df['log_XAUT'] - alpha
    
    # Test for stationarity on the spread using Augmented Dickey-Fuller
    adf_result = adfuller(df['spread'], autolag='AIC')
    print("\n--- ADF Test on Spread ---")
    print(f"ADF Statistic: {adf_result[0]:.4f}")
    print(f"p-value: {adf_result[1]:.4e}")
    for key, value in adf_result[4].items():
        print(f"Critical Value ({key}): {value:.4f}")
        
    if adf_result[1] < 0.05:
        print("\nResult: The spread IS stationary (Reject Null Hypothesis). PAXG and XAUT are cointegrated.")
    else:
        print("\nResult: The spread is NOT stationary at 5% significance level. Cointegration not found.")
        
    return df, alpha, beta

def simulate_zscore(df, rolling_window=1440):
    df['spread_mean'] = df['spread'].rolling(window=rolling_window).mean()
    df['spread_std'] = df['spread'].rolling(window=rolling_window).std()
    
    df['z_score'] = (df['spread'] - df['spread_mean']) / df['spread_std']
    df.dropna(inplace=True)
    
    return df

def plot_results(df, img_path):
    fig, axes = plt.subplots(3, 1, figsize=(14, 12), sharex=True)
    
    axes[0].plot(df.index, df['PAXG'], label='PAXG', color='blue')
    axes[0].plot(df.index, df['XAUT'], label='XAUT', color='orange')
    axes[0].set_title('PAXG and XAUT Prices')
    axes[0].set_ylabel('Price (USDT)')
    axes[0].legend()
    axes[0].grid(True)
    
    axes[1].plot(df.index, df['spread'], label='Spread', color='purple')
    axes[1].axhline(0, color='black', linestyle='--')
    axes[1].set_title('Cointegration Spread')
    axes[1].set_ylabel('Log Spread')
    axes[1].legend()
    axes[1].grid(True)
    
    axes[2].plot(df.index, df['z_score'], label='Z-Score', color='teal')
    axes[2].axhline(2.0, color='red', linestyle='--')
    axes[2].axhline(-2.0, color='red', linestyle='--')
    axes[2].axhline(0, color='black', linestyle='-')
    axes[2].set_title('Rolling Z-Score (1-Day Window)')
    axes[2].set_ylabel('Z-Score')
    axes[2].legend()
    axes[2].grid(True)
    
    plt.tight_layout()
    plt.savefig(img_path)
    print(f"\nPlot saved to {img_path}")

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Run detailed cointegration analysis on PAXG/XAUT")
    parser.add_argument("--paxg-platform", default="Aster", choices=["Hyperliquid", "Aster", "dYdX"],
                        help="Platform for PAXG data (default: Aster)")
    parser.add_argument("--xaut-platform", default="Aster", choices=["Hyperliquid", "Aster", "dYdX"],
                        help="Platform for XAUT data (default: Aster)")
    parser.add_argument("--rolling-window", type=int, default=60,
                        help="Rolling window in minutes for Z-score (default: 60)")
    args = parser.parse_args()

    df = load_data(platform_paxg=args.paxg_platform, platform_xaut=args.xaut_platform)
    if df is None:
        return
        
    df, alpha, beta = run_analysis(df)
    
    import json
    os.makedirs("data", exist_ok=True)
    with open("data/cointegration_params.json", "w") as f:
        json.dump({"BETA": float(beta), "ALPHA": float(alpha),
                   "PAXG_PLATFORM": args.paxg_platform, "XAUT_PLATFORM": args.xaut_platform}, f)
    print("Saved cointegration parameters to data/cointegration_params.json")
    
    print(f"\n--- Simulating Z-Score ({args.rolling_window}-minute rolling window) ---")
    df = simulate_zscore(df, rolling_window=args.rolling_window)
    
    dislocations = df[abs(df['z_score']) > 2.0]
    print(f"Found {len(dislocations)} minutes where |Z-score| > 2.0")
    if not dislocations.empty:
        print(f"  Max Z: {df['z_score'].max():.2f}, Min Z: {df['z_score'].min():.2f}")
    
    os.makedirs("logs", exist_ok=True)
    plot_path = f"logs/cointegration_{args.paxg_platform}_{args.xaut_platform}.png"
    plot_results(df, plot_path)

if __name__ == "__main__":
    main()
