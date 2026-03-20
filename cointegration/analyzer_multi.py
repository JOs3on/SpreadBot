import pandas as pd
import numpy as np
import statsmodels.api as sm
from statsmodels.tsa.stattools import adfuller
import os
import itertools

def evaluate_pair(paxg_file, xaut_file):
    if not os.path.exists(paxg_file) or not os.path.exists(xaut_file):
        return None
        
    paxg = pd.read_csv(paxg_file, index_col='datetime', parse_dates=True)
    xaut = pd.read_csv(xaut_file, index_col='datetime', parse_dates=True)
    
    # We only need the close prices
    df = pd.DataFrame({
        'PAXG': paxg['close'],
        'XAUT': xaut['close']
    })
    
    # Forward-fill any missing minutes to ensure continuity, then drop remaining NaNs at the start
    df.ffill(inplace=True)
    df.dropna(inplace=True)
    
    if len(df) < 100:
        return None

    # Log-transform prices
    df['log_PAXG'] = np.log(df['PAXG'])
    df['log_XAUT'] = np.log(df['XAUT'])
    
    # Cointegration test using Engle-Granger
    # We regress log_PAXG on log_XAUT: log_PAXG = alpha + beta * log_XAUT + epsilon
    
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
    
    for pax_plat, xaut_plat in itertools.product(platforms, platforms):
        paxg_file = f"data/{pax_plat}_PAXG_1m_24h.csv"
        xaut_file = f"data/{xaut_plat}_XAUT_1m_24h.csv"
        
        res = evaluate_pair(paxg_file, xaut_file)
        if res:
            coint_str = "Yes" if res['Cointegrated'] else "No"
            print(f"{pax_plat:<15} {xaut_plat:<15} {res['Beta']:<10.4f} {res['p_value']:<12.2e} {coint_str:<12} {res['Points']:<8}")
        else:
            print(f"{pax_plat:<15} {xaut_plat:<15} {'Insufficient data or missing files':<45}")

if __name__ == "__main__":
    main()
