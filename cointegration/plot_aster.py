import pandas as pd
import numpy as np
import statsmodels.api as sm
import matplotlib.pyplot as plt
import os

def main():
    paxg = pd.read_csv("data/Hyperliquid_PAXG_1m_24h.csv", index_col='datetime', parse_dates=True)
    xaut = pd.read_csv("data/Aster_XAUT_1m_24h.csv", index_col='datetime', parse_dates=True)
    
    df = pd.DataFrame({'PAXG': paxg['close'], 'XAUT': xaut['close']})
    df.ffill(inplace=True)
    df.dropna(inplace=True)
    
    df['log_PAXG'] = np.log(df['PAXG'])
    df['log_XAUT'] = np.log(df['XAUT'])
    
    X = sm.add_constant(df['log_XAUT'])
    y = df['log_PAXG']
    model = sm.OLS(y, X).fit()
    alpha = model.params['const']
    beta = model.params['log_XAUT']
    
    df['spread'] = df['log_PAXG'] - beta * df['log_XAUT'] - alpha
    
    # 60 min rolling window for Z-score
    rolling_window = 60
    df['spread_mean'] = df['spread'].rolling(window=rolling_window).mean()
    df['spread_std'] = df['spread'].rolling(window=rolling_window).std()
    df['z_score'] = (df['spread'] - df['spread_mean']) / df['spread_std']
    
    fig, axes = plt.subplots(3, 1, figsize=(14, 12), sharex=True)
    
    axes[0].plot(df.index, df['PAXG'], label='PAXG (Hyperliquid)', color='blue')
    axes[0].plot(df.index, df['XAUT'], label='XAUT (Aster)', color='orange')
    axes[0].set_title('Cross-Exchange Prices: HL PAXG vs Aster XAUT')
    axes[0].set_ylabel('Price (USDT)')
    axes[0].legend()
    axes[0].grid(True)
    
    axes[1].plot(df.index, df['spread'], label=f'Spread (Beta={beta:.4f})', color='purple')
    axes[1].axhline(0, color='black', linestyle='--')
    axes[1].set_title('Cointegration Spread')
    axes[1].set_ylabel('Log Spread')
    axes[1].legend()
    axes[1].grid(True)
    
    axes[2].plot(df.index, df['z_score'], label='Z-Score', color='teal')
    axes[2].axhline(2.0, color='red', linestyle='--')
    axes[2].axhline(-2.0, color='red', linestyle='--')
    axes[2].axhline(0, color='black', linestyle='-')
    axes[2].set_title('Rolling Z-Score (1-Hour Window)')
    axes[2].set_ylabel('Z-Score')
    axes[2].legend()
    axes[2].grid(True)
    
    plt.tight_layout()
    os.makedirs("/Users/jose/.gemini/antigravity/brain/7b00d1ec-385c-4b77-8ef7-31154f65b114", exist_ok=True)
    img_path = "/Users/jose/.gemini/antigravity/brain/7b00d1ec-385c-4b77-8ef7-31154f65b114/hl_aster_analysis.png"
    plt.savefig(img_path)
    print(f"Plot saved to {img_path}")

if __name__ == "__main__":
    main()
