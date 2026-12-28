"""
Manual Close Script - Terminal fallback for closing trades.
Usage: python manual_close.py BTCUSDT
"""
import json
import sys
import time
import urllib.request

def get_current_price(sym):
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
        sys.exit(1)
        
    sym = sys.argv[1].upper()
    if not sym.endswith("USDT"):
        sym += "USDT"
        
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
        sys.exit(1)
        
    t = st["open"].pop(sym)
    buy = t["side"] == "BUY"
    
    current = get_current_price(sym)
    if current is None:
        sys.exit(1)
        
    pnl = ((current - t["entry"]) / t["entry"] * 100) if buy else ((t["entry"] - current) / t["entry"] * 100)
    
    st["stats"]["manual_close"] = st["stats"].get("manual_close", 0) + 1
    st["stats"]["pnl"] = round(st["stats"]["pnl"] + pnl, 4)
    
    hist = st.setdefault("history", [])
    hist.append({
        "sym": sym, "side": t["side"], "grade": t.get("grade"), 
        "result": "manual_close", "pnl": round(pnl, 3), 
        "entry": t["entry"], "exit": current,
        "opened": int(t["time"]), "closed": int(time.time())
    })
    del hist[:-1000]
    
    with open(state_file, "w") as f:
        json.dump(st, f, indent=1, sort_keys=True)
        
    print(f"✅ Closed {sym} ({t['side']})")
    print(f"💼 PnL: {pnl:+.2f}%")

if __name__ == "__main__":
    main()
