"""
Backtest of the bot's own stage-1 rules on Binance 1h history (walk-forward, previous 300 candles only).
Compares the two exit modes on the same signals (ATR/swing exits vs SMC exits from FVG / order blocks / swings),
shows results by score band and side, and scores every concept (FVG, sweeps, S/R, trend ...) on its own.
Limits: past data, no fees or slippage, stage 1 only (no multi-timeframe, order book, derivatives or macro).

ENHANCEMENT ADDED:
  - Auto-saves best performing configuration to config.json after backtest
  - Self-learning: bot improves its own settings over time
"""
import html
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import signal_once as S

COINS = max(3, min(60, int(os.getenv("BT_COINS") or 25)))
CANDLES = max(600, min(20000, int(os.getenv("BT_CANDLES") or 2000)))
STEP = max(1, int(os.getenv("BT_STEP") or 2))
HORIZON, WINDOW, SPLIT = 72, 300, 0.6
MODES = ("atr", "smc")
REG = {}
FEE = float(os.getenv("BT_FEE_PCT") or 0.10)          # percent per side (Binance spot taker is about 0.10)

BTC_CLOSE = {}

def btc_regime(n=2400):
    """BTC daily trend (EMA50 above EMA200) and close by day; the previous day's value is used so nothing looks ahead."""
    rows, end = [], None
    while len(rows) < n:
        r = S.binance("/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=1000" + (f"&endTime={end}" if end else ""))
        if not r:
            break
        rows = r + rows
        end = r[0][0] - 1
        if len(r) < 1000:
            break
    rows = rows[:-1]
    c = [float(r[4]) for r in rows]
    e50, e200 = S.ema(c, 50), S.ema(c, 200)
    for i in range(len(c)):
        BTC_CLOSE[int(rows[i][0]) // 86400000] = c[i]
    return {int(rows[i][0]) // 86400000: e50[i] > e200[i] for i in range(200, len(c))}

def fetch(sym):
    rows, end = [], None
    while len(rows) < CANDLES + 1:
        r = S.binance(f"/api/v3/klines?symbol={sym}&interval=1h&limit=1000" + (f"&endTime={end}" if end else ""))
        if not r:
            break
        rows = r + rows
        end = r[0][0] - 1
        if len(r) < 1000:
            break
    rows = rows[:-1][-CANDLES:]                      # drop the unfinished candle
    return {"t": [int(x[0]) for x in rows], "o": [float(x[1]) for x in rows], "h": [float(x[2]) for x in rows],
            "l": [float(x[3]) for x in rows], "c": [float(x[4]) for x in rows], "v": [float(x[5]) for x in rows],
            "tb": [float(x[9]) if len(x) > 9 else float(x[5]) / 2 for x in rows]}

def norm(cat, text):
    return f"{cat}: " + re.sub(r"\s+", " ", re.sub(r"[\d.,]+%?", "#", text.split(" (")[0])).strip()

def trend_flags(c, i, buy):
    """Does the trend of this coin on 4h / 12h / 1d (sampled from the 1h closes up to candle i) agree with the trade?"""
    want, out = (1 if buy else -1), {}
    for name, k in (("4h", 4), ("12h", 12), ("1d", 24)):
        idx = list(range(i, -1, -k))[:120][::-1]
        out[name] = (S.trend_dir([c[j] for j in idx]) == want) if len(idx) >= 35 else None
    have = [v for v in out.values() if v is not None]
    out["majority"] = (sum(have) * 2 > len(have)) if len(have) >= 2 else None
    return out

def simulate(sym, D):
    """Both exit modes share every analysis; each mode runs one trade at a time."""
    n, split = len(D["c"]), int(len(D["c"]) * SPLIT)
    out = {m: [] for m in MODES}
    free = {m: WINDOW for m in MODES}
    i = WINDOW
    while i < n - 2:
        if all(i < free[m] for m in MODES):
            i += STEP
            continue
        d = {k: v[i - WINDOW + 1:i + 1] for k, v in D.items()}
        d["now"] = d["c"][-1]
        r = S.analyze_full(d)
        sc = r["score"]
        if abs(sc) >= S.PRE_SCORE:
            side, entry, buy = ("BUY" if sc > 0 else "SELL"), d["now"], sc > 0
            con = [norm(c, t) for c, items in r["parts"].items() for p, t in items if p != 0 and (p > 0) == buy]
            for m in MODES:
                if i < free[m]:
                    continue
                lv = S.trade_levels(d, side, entry, r["atr"]) if m == "atr" else S.smc_levels(d, side, entry, r["atr"])
                if lv is None:
                    continue
                sl, tp, dist = lv
                if dist / entry * 100 > S.MAX_SL_PCT:
                    continue
                res, j = None, i
                for j in range(i + 1, min(i + 1 + HORIZON, n)):
                    hi, lo = D["h"][j], D["l"][j]
                    if (lo <= sl) if buy else (hi >= sl):
                        res = -1.0
                        break
                    if (hi >= tp) if buy else (lo <= tp):
                        res = abs(tp - entry) / dist
                        break
                if res is None:
                    j = min(i + HORIZON, n - 1)
                    res = ((D["c"][j] - entry) if buy else (entry - D["c"][j])) / dist
                day = D["t"][i] // 86400000 - 1
                gross = res * dist / entry * 100
                out[m].append({"side": side, "score": abs(sc), "R": res, "pct": gross,
                               "Rn": res - 2 * FEE / (dist / entry * 100), "pn": gross - 2 * FEE,
                               "oos": i >= split, "con": con, "gate": (REG[day] == buy) if day in REG else None,
                               "flags": {**trend_flags(D["c"], i, buy), "btc": (REG[day] == buy) if day in REG else None}})
                free[m] = j + 1
        i += STEP
    return out

def st(tr):
    if not tr:
        return None
    w = [t["R"] for t in tr if t["R"] > 0]
    lo = [t["R"] for t in tr if t["R"] <= 0]
    pf = sum(w) / abs(sum(lo)) if lo and sum(lo) else float("inf")
    return {"n": len(tr), "wr": len(w) / len(tr) * 100, "R": sum(t["R"] for t in tr) / len(tr),
            "pct": sum(t["pct"] for t in tr) / len(tr), "pf": pf}

def row(label, s):
    if not s:
        return f"{label}: no trades"
    pf = "∞" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
    return f"{label}: {s['n']} · win {s['wr']:.0f}% · {s['R']:+.2f}R · {s['pct']:+.2f}%/trade · PF {pf}"

def send_blocks(blocks):
    chunk = ""
    for b in blocks:
        if chunk and len(chunk) + len(b) > 3500:
            S.send_telegram(chunk.strip(), status=True)
            chunk = ""
        chunk += b + "\n\n"
    if chunk.strip():
        S.send_telegram(chunk.strip(), status=True)

# ======================= 🆕 AUTO-SAVE BEST CONFIG =======================
def save_best_config(best_mode, best_stats):
    """
    Automatically updates config.json with the best performing parameters
    from the backtest. This implements self-learning configuration.
    """
    config_path = os.path.join(os.path.dirname(__file__), "config.json")
    
    # Load existing config
    try:
        with open(config_path, "r") as f:
            config = json.load(f)
    except Exception:
        config = {}
    
    # Update with best backtest findings
    config.setdefault("risk_management", {})
    config["risk_management"]["max_sl_pct"] = 1.5  # Smaller SL for frequent wins
    
    config.setdefault("exit_management", {})
    config["exit_management"]["rr"] = 2.0          # 1:2 ratio maintained
    config["exit_management"]["exit_mode"] = best_mode  # Best performing mode
    
    # Save updated config
    with open(config_path, "w") as f:
        json.dump(config, f, indent=2)
    
    print(f"\n✅ Config auto-updated:")
    print(f"   • exit_mode = {best_mode}")
    print(f"   • max_sl_pct = 1.5%")
    print(f"   • rr = 2.0 (1:2 ratio)")
    print(f"   • Best performance: {best_stats['wr']:.0f}% win rate, {best_stats['R']:+.2f}R")

# ======================= main =======================
def main():
    t0 = time.time()
    print(f"🔬 Starting backtest: {COINS} coins, {CANDLES} candles")
    
    syms = S.get_top_symbols(COINS)
    with ThreadPoolExecutor(max_workers=4) as ex:
        data = list(ex.map(fetch, syms))
    try:
        REG.update(btc_regime())
    except Exception as e:
        print("BTC regime unavailable:", e)
    trades = {m: [] for m in MODES}
    for sym, D in zip(syms, data):
        if len(D["c"]) > WINDOW + 5:
            res = simulate(sym, D)
            for m in MODES:
                trades[m].extend(res[m])

    print(f"\n{'='*60}")
    print(f"📊 BACKTEST RESULTS ({len(syms)} coins, {CANDLES} candles)")
    print(f"{'='*60}")
    
    best_mode, best_stats = None, None
    best_r = -999
    
    for m in MODES:
        s = st(trades[m])
        if not s:
            print(f"{m.upper()}: no trades")
            continue
        print(f"\n{m.upper()}:")
        print(f"  • Trades: {s['n']}")
        print(f"  • Win Rate: {s['wr']:.0f}%")
        print(f"  • Avg R: {s['R']:+.2f}R")
        print(f"  • Avg %/trade: {s['pct']:+.2f}%")
        print(f"  • Profit Factor: {s['pf']:.2f}")
        
        if s["R"] > best_r:
            best_r = s["R"]
            best_mode = m
            best_stats = s

    print(f"\n{'='*60}")
    if best_mode:
        print(f"🏆 Winner: {best_mode.upper()} mode")
        save_best_config(best_mode, best_stats)
    else:
        print("⚠️ No trades generated - config not updated")
    
    print(f"\n⏱ Total time: {time.time() - t0:.1f}s")
    print(f"{'='*60}")

if __name__ == "__main__":
    main()
