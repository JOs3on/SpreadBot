import pandas as pd
import numpy as np
import statsmodels.api as sm
import itertools
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import time

def calculate_half_life(spread_series):
    """
    Calculates the half-life of mean reversion using the Ornstein-Uhlenbeck process.
    dy = theta * (mu - y) * dt + sigma * dW
    """
    # Shift the series by 1 to get y_{t-1}
    y_prev = spread_series.shift(1).dropna()
    # Delta y_t = y_t - y_{t-1}
    delta_y = spread_series.diff().dropna()
    
    # Align the series
    y_prev, delta_y = y_prev.align(delta_y, join='inner')
    
    # Regress delta_y on y_prev
    X = sm.add_constant(y_prev)
    model = sm.OLS(delta_y, X).fit()
    b = model.params.iloc[1] # Coefficient of y_prev
    
    # Half-life = -ln(2) / b
    if b >= 0:
        return float('inf') # Not mean-reverting
    half_life = -np.log(2) / b
    return half_life

def simulate_strategy(data, entry_z, exit_z, max_hold_min, hysteresis_z, beta, hold_seconds=15):
    """
    Simulates the actual state machine logic over the historical data.
    """
    prices_paxg = data['PAXG'].values
    prices_xaut = data['XAUT'].values
    z_scores = data['z_score'].values
    
    dislocation_active = False
    dislocation_start_idx = 0
    
    position = None
    trades = []
    
    for i in range(len(data)):
        z = z_scores[i]
        
        # Skip NaNs (rolling window warmup)
        if np.isnan(z):
            continue
            
        abs_z = abs(z)
        paxg_px = prices_paxg[i]
        xaut_px = prices_xaut[i]
        
        # 1. Position Management
        if position is not None:
            hold_time_mins = i - position['entry_idx'] # 1 index = 1 minute
            
            close_reason = None
            if abs_z < exit_z:
                close_reason = "TAKE_PROFIT"
            elif hold_time_mins >= max_hold_min:
                close_reason = "TIME_STOP"
            elif abs_z > 4.0: # Hard stop blowout
                close_reason = "BLOWOUT_STOP"
            elif position['direction'] == 'SHORT_PAXG' and z < -exit_z:
                close_reason = "REVERSION_OVERSHOOT"
            elif position['direction'] == 'LONG_PAXG' and z > exit_z:
                close_reason = "REVERSION_OVERSHOOT"
                
            if close_reason:
                # Calculate PnL (in percentage)
                if position['direction'] == 'SHORT_PAXG':
                    ret_paxg = (position['entry_paxg'] - paxg_px) / position['entry_paxg']
                    ret_xaut = (xaut_px - position['entry_xaut']) / position['entry_xaut']
                else: # LONG_PAXG
                    ret_paxg = (paxg_px - position['entry_paxg']) / position['entry_paxg']
                    ret_xaut = (position['entry_xaut'] - xaut_px) / position['entry_xaut']
                    
                combined_ret = (ret_paxg + beta * ret_xaut) / (1 + beta)
                
                trades.append({
                    'entry_idx': position['entry_idx'],
                    'exit_idx': i,
                    'direction': position['direction'],
                    'hold_mins': hold_time_mins,
                    'pnl_pct': combined_ret,
                    'reason': close_reason
                })
                position = None
                dislocation_active = False
            
            continue # Don't open a new trade immediately
            
        # 2. Signal Detection
        if not dislocation_active and abs_z >= entry_z:
            dislocation_active = True
            dislocation_start_idx = i
            
        elif dislocation_active:
            if abs_z < hysteresis_z:
                dislocation_active = False
            else:
                elapsed_mins = i - dislocation_start_idx
                # Wait 1 minute (effectively our 15s timer matching since data is 1m resolution)
                if elapsed_mins >= 1: 
                    direction = 'SHORT_PAXG' if z > 0 else 'LONG_PAXG'
                    position = {
                        'entry_idx': i,
                        'direction': direction,
                        'entry_paxg': paxg_px,
                        'entry_xaut': xaut_px
                    }
                    dislocation_active = False
                    
    return trades

def evaluate_params(args):
    data, entry_z, exit_z, max_hold_min, hysteresis_z, beta = args
    trades = simulate_strategy(data, entry_z, exit_z, max_hold_min, hysteresis_z, beta)
    
    if not trades:
        return {'entry_z': entry_z, 'exit_z': exit_z, 'max_hold_min': max_hold_min, 
                'total_trades': 0, 'win_rate': 0.0, 'total_pnl': 0.0, 'sharpe': 0.0}
        
    df_trades = pd.DataFrame(trades)
    wins = len(df_trades[df_trades['pnl_pct'] > 0])
    total_trades = len(df_trades)
    win_rate = wins / total_trades if total_trades > 0 else 0
    total_pnl = df_trades['pnl_pct'].sum()
    
    # Pseudo-sharpe (return / std dev of returns)
    std_pnl = df_trades['pnl_pct'].std()
    sharpe = (df_trades['pnl_pct'].mean() / std_pnl) * np.sqrt(total_trades) if std_pnl > 0 else 0.0
    
    return {
        'entry_z': entry_z,
        'exit_z': exit_z,
        'max_hold_min': max_hold_min,
        'total_trades': total_trades,
        'win_rate': round(win_rate * 100, 2),
        'total_pnl_pct': round(total_pnl * 100, 4),
        'sharpe': round(sharpe, 2)
    }

def main():
    print("Loading datasets (Hyperliquid PAXG vs Aster XAUT)...")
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
    
    # 1. Half-Life Calculation
    half_life_mins = calculate_half_life(df['spread'])
    print(f"Spread Half-Life (Ornstein-Uhlenbeck): {half_life_mins:.2f} minutes")
    
    # Calculate rolling dynamic Z-score
    window = 120 # 2-hour rolling window for agile baseline
    df['spread_mean'] = df['spread'].rolling(window=window).mean()
    df['spread_std'] = df['spread'].rolling(window=window).std()
    df['z_score'] = (df['spread'] - df['spread_mean']) / df['spread_std']
    
    # 2. Grid Search Setup
    entry_zs = [1.5, 2.0, 2.5]
    exit_zs = [0.0, 0.3, 0.5, 1.0]
    
    # Base max hold on half-life (e.g. 1x, 2x, 3x half-life)
    hl = int(half_life_mins) if half_life_mins < 1000 else 60
    base_holds = [15, 30, 60]
    if hl not in base_holds and hl > 0 and hl < 240:
        base_holds.append(hl)
        base_holds.append(hl * 2)
    max_hold_mins = sorted(list(set(base_holds)))
    
    grid = list(itertools.product(entry_zs, exit_zs, max_hold_mins))
    print(f"\nStarting grid search over {len(grid)} parameter combinations...")
    
    args_list = [(df, ez, xz, mhm, ez - 0.2, beta) for ez, xz, mhm in grid]
    
    start_time = time.time()
    results = []
    
    # Vectorized / Parallel backtesting
    with ProcessPoolExecutor(max_workers=multiprocessing.cpu_count()) as executor:
        for res in executor.map(evaluate_params, args_list):
            results.append(res)
            
    df_res = pd.DataFrame(results)
    df_res = df_res[df_res['total_trades'] > 0] # Filter out param sets with no trades
    
    if df_res.empty:
        print("No profitable trades found in any parameter combination.")
        return
        
    df_sorted = df_res.sort_values(by='total_pnl_pct', ascending=False)
    
    print(f"Grid search completed in {time.time() - start_time:.2f}s")
    print("\n--- Top 5 Parameter Sets by Total Return ---")
    print(df_sorted.head(5).to_string(index=False))
    
    df_sharpe = df_res.sort_values(by='sharpe', ascending=False)
    print("\n--- Top 5 Parameter Sets by Sharpe Ratio ---")
    print(df_sharpe.head(5).to_string(index=False))
    
    # Save the absolute best config for paper trader
    best = df_sharpe.iloc[0]
    print(f"\n✅ Optimal Configuration Selected (Highest Sharpe):")
    print(f"ENTRY_Z: {best['entry_z']}, EXIT_Z: {best['exit_z']}, MAX_HOLD_MIN: {best['max_hold_min']}")
    
    import json
    with open("data/optimal_params.json", "w") as f:
        json.dump({
            "ENTRY_Z": best['entry_z'],
            "EXIT_Z": best['exit_z'],
            "MAX_HOLD_MIN": int(best['max_hold_min']),
            "BETA": float(beta),
            "ALPHA": float(alpha)
        }, f)
    print("Saved optimal config to data/optimal_params.json")

if __name__ == "__main__":
    main()
