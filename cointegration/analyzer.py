import pandas as pd
import numpy as np
import statsmodels.api as sm
from statsmodels.tsa.stattools import adfuller
import matplotlib.pyplot as plt
import os

def load_data():
    if not os.path.exists("data/PAXG_1m_24h.csv") or not os.path.exists("data/XAUT_1m_24h.csv"):
        print("Data files not found. Run data_fetcher.py first.")
        return None
        
    paxg = pd.read_csv("data/PAXG_1m_24h.csv", index_col='datetime', parse_dates=True)
    xaut = pd.read_csv("data/XAUT_1m_24h.csv", index_col='datetime', parse_dates=True)
    
    # We only need the close prices
    df = pd.DataFrame({
        'PAXG': paxg['c'],
        'XAUT': xaut['c']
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
    # We regress log_PAXG on log_XAUT: log_PAXG = alpha + beta * log_XAUT + epsilon
    
    X = sm.add_constant(df['log_XAUT'])
    y = df['log_PAXG']
    
    model = sm.OLS(y, X).fit()
    print("--- OLS Regression Results ---")
    print(model.summary().tables[1])
    
    alpha = model.params['const']
    beta = model.params['log_XAUT']
    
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

def simulate_zscore(df, rolling_window=1440): # 1440 minutes = 1 day rolling window
    # Calculate rolling mean and std dev to construct a dynamic Z-Score
    df['spread_mean'] = df['spread'].rolling(window=rolling_window).mean()
    df['spread_std'] = df['spread'].rolling(window=rolling_window).std()
    
    df['z_score'] = (df['spread'] - df['spread_mean']) / df['spread_std']
    df.dropna(inplace=True)
    
    return df

def plot_results(df, img_path):
    fig, axes = plt.subplots(3, 1, figsize=(14, 12), sharex=True)
    
    # Plot 1: Prices
    axes[0].plot(df.index, df['PAXG'], label='PAXG', color='blue')
    axes[0].plot(df.index, df['XAUT'], label='XAUT', color='orange')
    axes[0].set_title('PAXG and XAUT Prices')
    axes[0].set_ylabel('Price (USDT)')
    axes[0].legend()
    axes[0].grid(True)
    
    # Plot 2: Spread
    axes[1].plot(df.index, df['spread'], label='Spread', color='purple')
    axes[1].axhline(0, color='black', linestyle='--')
    axes[1].set_title('Cointegration Spread')
    axes[1].set_ylabel('Log Spread')
    axes[1].legend()
    axes[1].grid(True)
    
    # Plot 3: Z-Score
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
    df = load_data()
    if df is None:
        return
        
    df, alpha, beta = run_analysis(df)
    
    import json
    with open("data/cointegration_params.json", "w") as f:
        json.dump({"BETA": float(beta), "ALPHA": float(alpha)}, f)
    print("Saved cointegration parameters to data/cointegration_params.json")
    
    print("\n--- Simulating Z-Score (1-Hour rolling window) ---")
    df = simulate_zscore(df, rolling_window=60)
    
    # Find points where dislocation is > 2 sigma
    dislocations = df[abs(df['z_score']) > 2.0]
    print(f"Found {len(dislocations)} minutes where |Z-score| > 2.0")
    
    os.makedirs("/Users/jose/PL_Clone/SpreadBot/logs", exist_ok=True)
    plot_path = "/Users/jose/PL_Clone/SpreadBot/logs/cointegration_analysis_24h.png"
    plot_results(df, plot_path)

if __name__ == "__main__":
    main()
