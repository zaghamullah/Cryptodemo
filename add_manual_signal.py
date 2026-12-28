"""
Add Manual Signal Script - Terminal fallback for adding signals.
Use this if dashboard button doesn't work or proxy is unavailable.

Usage:
    python add_manual_signal.py BTCUSDT BUY 65000 64000 67000
    python add_manual_signal.py ETHUSDT SELL 3000 3100 2800
"""
import json
import sys
import time

def main():
    if len(sys.argv) < 6:
        print("Usage: python add_manual_signal.py <SYMBOL> <SIDE> <ENTRY> <SL> <TP>")
        print("Example: python add_manual_signal.py BTCUSDT BUY 65000 64000 67000")
        sys.exit(1)
        
    sym = sys.argv[1].upper()
    side = sys.argv[2].upper()
    entry = float(sys.argv[3])
    sl = float(sys.argv[4])
    tp = float(sys.argv[5])
    
    if not sym.endswith("USDT"):
        sym += "USDT"
    if side not in ["BUY", "SELL"]:
        print("❌ Side must be BUY or SELL")
        sys.exit(1)
        
    # Try multiple state file locations
    state_files = ["data/state.json", "state.json"]
    state_file = None
    st = None
    
    for sf in state_files:
        try:
            with open(sf, "r") as f:
                st = json.load(f)
            state_file = sf
            break
        except Exception:
            continue
    
    if st is None:
        st = {
            "open": {},
            "stats": {"tp": 0, "sl": 0, "exp": 0, "pnl": 0.0, "manual_close": 0, "auto_close": 0},
            "history": [],
            "signals": {}
        }
        state_file = "data/state.json"
        
    st["open"][sym] = {
        "sym": sym, "side": side, "entry": entry, "sl": sl, "tp": tp, 
        "time": time.time(), "grade": "MANUAL"
    }
    
    with open(state_file, "w") as f:
        json.dump(st, f, indent=1, sort_keys=True)
        
    print(f"✅ Successfully added manual signal: {sym} {side}")
    print(f"Entry: {entry} | SL: {sl} | TP: {tp}")

if __name__ == "__main__":
    main()
