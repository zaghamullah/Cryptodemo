"""
Manual Close Script - Terminal fallback for closing trades.
Use this if dashboard button doesn't work or proxy is unavailable.

Usage:
    python manual_close.py BTCUSDT
    python manual_close.py ETHUSDT
"""
import json
import sys
import time
import urllib.request

def get_current_price(sym):
    """Fetch current price from Binance."""
    try:
        url = f"https://api.binance.com/api/v3/ticker/price?symbol={sym}"
        req = urllib.request.Request(url, headers={"User-Agent": "manual-close-bot"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return float(json.loads(r.read().decode())["price"])
    except Exception as e:
        print(f"❌ Price fetch error: {e}")
        return None

def main():
    if len(sys.argv) < 2:
        print("Usage: python manual_close.py <SYMBOL>")
        print("Example: python manual_close.py BTCUSDT")
        sys.exit(1)
        
    sym = sys.argv[1].upper()
    if not sym.endswith("USDT"):
        sym += "USDT"
        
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
        print("❌ Could not read state.json")
        sys.exit(1)
        
    if sym not in st.get("open", {}):
        print(f"❌ {sym} is not in open trades.")
        print(f"Open trades: {list(st.get('open', {}).keys())}")
        sys.exit(1)
        
    t = st["open"].pop(sym)
    buy = t["side"] == "BUY"
    
    current = get_current_price(sym)
    if current is None:
        print("❌ Could not fetch current price.")
        sys.exit(1)
        
    pnl = ((current - t["entry"]) / t["entry"] * 100) if buy else ((t["entry"] - current) / t["entry"] * 100)
    
    # Update stats
    st["stats"]["manual_close"] = st["stats"].get("manual_close", 0) + 1
    st["stats"]["pnl"] = round(st["stats"]["pnl"] + pnl, 4)
    
    # Add to history
    hist = st.setdefault("history", [])
    hist.append({
        "sym": sym, "side": t["side"], "grade": t.get("grade"), 
        "result": "manual_close", "pnl": round(pnl, 3), 
        "entry": t["entry"], "exit": current,
        "opened": int(t["time"]), "closed": int(time.time())
    })
    del hist[:-1000]
    
    # Save state
    with open(state_file, "w") as f:
        json.dump(st, f, indent=1, sort_keys=True)
        
    print(f"✅ Successfully closed {sym} ({t['side']})")
    print(f"📈 Entry: {t['entry']}")
    print(f"📈 Exit: {current}")
    print(f"💼 PnL: {pnl:+.2f}%")
    print(f"💼 Total PnL: {st['stats']['pnl']:+.2f}%")

if __name__ == "__main__":
    main()
