"""
State Update Handler - Thread-safe with file locking.
Handles manual close/add actions from dashboard.
Uses price validation and creates backups before updates.
"""
import json
import os
import sys
import time
import fcntl
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))

# ✅ AMENDMENT 1: Imports ko optional banaya (agar files nahi hain to fallback use hoga)
try:
    from price_validator import get_price_with_fallback
    from backup_manager import backup_state
    ENHANCEMENTS_AVAILABLE = True
except ImportError:
    ENHANCEMENTS_AVAILABLE = False
    
    # Fallback: Binance API se price lo
    def get_price_with_fallback(sym, fallback):
        """Fallback price fetcher if price_validator not available."""
        try:
            url = f"https://api.binance.com/api/v3/ticker/price?symbol={sym}"
            with urllib.request.urlopen(url, timeout=10) as r:
                return float(json.loads(r.read().decode())['price'])
        except Exception:
            return fallback
    
    # Fallback: Empty backup (no-op)
    def backup_state(state_file):
        """Fallback backup if backup_manager not available."""
        pass


def safe_file_update(state_file, update_fn):
    """Thread-safe file update with locking."""
    max_retries = 3
    
    for attempt in range(max_retries):
        try:
            with open(state_file, 'r+') as f:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                
                try:
                    f.seek(0)
                    state = json.load(f)
                    state = update_fn(state)
                    
                    temp_file = state_file + '.tmp'
                    with open(temp_file, 'w') as tmp:
                        json.dump(state, tmp, indent=1, sort_keys=True)
                    
                    os.replace(temp_file, state_file)
                    return True
                    
                finally:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                    
        except Exception as e:
            print(f"Attempt {attempt + 1} failed: {e}")
            if attempt < max_retries - 1:
                time.sleep(1)
    
    return False


def handle_close(state, payload):
    """Handle manual close action."""
    sym = payload.get('sym', '').upper()
    if not sym.endswith('USDT'):
        sym += 'USDT'
    
    if sym not in state.get('open', {}):
        print(f"⚠️ {sym} not found in open trades")
        return state
    
    trade = state['open'].pop(sym)
    buy = trade['side'] == 'BUY'
    
    current_price = payload.get('current_price')
    
    # ✅ AMENDMENT 2: Price validation ko safe banaya (try/except + fallback)
    if not current_price:
        try:
            current_price = get_price_with_fallback(sym, trade['entry'])
        except Exception:
            current_price = trade['entry']
    
    if not current_price:
        print(f"⚠️ Could not get price for {sym}, re-adding trade")
        state['open'][sym] = trade
        return state
    
    if buy:
        pnl = ((current_price - trade['entry']) / trade['entry']) * 100
    else:
        pnl = ((trade['entry'] - current_price) / trade['entry']) * 100
    
    state['stats']['manual_close'] = state['stats'].get('manual_close', 0) + 1
    state['stats']['pnl'] = round(state['stats']['pnl'] + pnl, 4)
    
    hist = state.setdefault('history', [])
    hist.append({
        'sym': sym,
        'side': trade['side'],
        'grade': trade.get('grade', 'MANUAL'),
        'result': 'manual_close',
        'pnl': round(pnl, 3),
        'entry': trade['entry'],
        'exit': current_price,
        'opened': int(trade['time']),
        'closed': int(payload.get('timestamp', time.time())),
        'source': 'dashboard'
    })
    del hist[:-1000]
    
    print(f"✅ Closed {sym} ({trade['side']}): PnL {pnl:+.2f}%")
    return state


def handle_add(state, payload):
    """Handle manual add action."""
    sym = payload.get('sym', '').upper()
    if not sym.endswith('USDT'):
        sym += 'USDT'
    
    side = payload.get('side', 'BUY').upper()
    entry = float(payload.get('entry', 0))
    sl = float(payload.get('sl', 0))
    tp = float(payload.get('tp', 0))
    
    if side not in ['BUY', 'SELL'] or entry <= 0 or sl <= 0 or tp <= 0:
        print(f"⚠️ Invalid parameters for {sym}")
        return state
    
    state['open'][sym] = {
        'sym': sym,
        'side': side,
        'entry': entry,
        'sl': sl,
        'tp': tp,
        'time': payload.get('timestamp', time.time()),
        'grade': 'MANUAL',
        'source': 'dashboard'
    }
    
    state.setdefault('signals', {})[sym] = side
    
    print(f"✅ Added manual signal: {sym} {side} @ {entry}")
    return state


def main():
    payload_str = os.environ.get('PAYLOAD', '{}')
    
    try:
        payload = json.loads(payload_str)
    except json.JSONDecodeError as e:
        print(f"❌ Invalid payload: {e}")
        return
    
    action = payload.get('action')
    if not action:
        print("❌ No action specified")
        return
    
    # ✅ FIX: Force path to data/state.json and create if missing
    state_file = 'data/state.json'
    os.makedirs('data', exist_ok=True)
    
    if not os.path.exists(state_file):
        print(f"⚠️ {state_file} not found. Creating new state file...")
        initial_state = {
            "open": {},
            "stats": {"tp": 0, "sl": 0, "exp": 0, "pnl": 0.0, "auto_close": 0, "manual_close": 0},
            "history": [],
            "signals": {}
        }
        with open(state_file, 'w') as f:
            json.dump(initial_state, f, indent=1, sort_keys=True)
    
    print(f"📥 Processing: {action}")
    
    try:
        backup_state(state_file)
    except Exception:
        pass
    
    def update_fn(state):
        if action == 'close':
            return handle_close(state, payload)
        elif action == 'add':
            return handle_add(state, payload)
        return state
    
    if safe_file_update(state_file, update_fn):
        print(f"💾 State saved successfully")
    else:
        print(f"❌ Failed to save state")

if __name__ == '__main__':
    main()
