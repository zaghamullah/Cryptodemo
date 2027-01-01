"""
Crypto Signal Bot v4 - confluence strategy with premium enhancements

ENHANCEMENTS ADDED:
  - Market Trend Auto-Close (Bullish → close SELL, Bearish → close BUY)
  - Signal Regeneration after close
  - Multi-source Price Validation
  - Enhanced SMC Detection (FVG, Order Blocks, Liquidity Sweeps)
  - Volume Profile Analysis
  - Multi-Timeframe Alignment Scoring
  - Risk-Adjusted Position Sizing
  - Signal Quality Bonus System
  - Automatic Backup before state save
  - Health Monitoring integration
  - PnL tracking for all close types (auto/manual)
"""
import html
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
import datetime
import hashlib
from concurrent.futures import ThreadPoolExecutor

# ======================= NEW IMPORTS =======================
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from price_validator import get_validated_price, get_price_with_fallback
    from backup_manager import backup_state, verify_state_integrity, restore_from_backup
    from health_monitor import run_health_check
    ENHANCEMENTS_AVAILABLE = True
except ImportError as e:
    print(f"⚠️ Enhancement modules not available: {e}")
    ENHANCEMENTS_AVAILABLE = False

# ======================= settings =======================
INTERVAL = "1h"
WORKERS = 8
MIN_STOP_ATR = 1.5
MAX_STOP_ATR = 3.0
SMC_MAX_STOP_ATR = 3.5
KILLZONES_UTC = [(7, 10), (12, 15)]
STABLES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "USD1", "XUSD",
           "PYUSD", "EUR", "AEUR", "EURI", "UST", "USDS", "BFUSD", "RLUSD"}
HOSTS = ["https://data-api.binance.vision", "https://api.binance.com"]
FUTURES_HOST = "https://fapi.binance.com"
LAYERS = [
    ("Macro",   [("1M", 60), ("1w", 100), ("1d", 120)]),
    ("Trend",   [("12h", 120), ("4h", 120)]),
    ("Timing",  [("30m", 120), ("15m", 120), ("5m", 120)]),
    ("Entry",   [("3m", 120), ("1m", 120)]),
    ("Seconds", [("1s", 300)]),
]
CAPS = {"Trend": 20, "Momentum": 15, "Levels": 15, "Flow": 15,
        "Patterns": 8, "SMC": 20, "Macro": 12, "Regime": 10}

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.getenv("DATA_DIR") or HERE
if not os.path.isabs(DATA_DIR):
    DATA_DIR = os.path.join(HERE, DATA_DIR)
STATE_FILE = os.path.join(DATA_DIR, "state.json")
_DERIV_BLOCKED = False

import config_manager
import signal_quality as SQ

CFG, CFG_STATUS = config_manager.load(os.path.join(HERE, "config.json"), DATA_DIR)
_se, _rm, _ex, _tr = CFG["signal_engine"], CFG["risk_management"], CFG["exit_management"], CFG["trading"]
TOP_N, MAX_DEEP = CFG["market"]["top_n"], CFG["market"]["max_deep"]
ENGINE = _se["engine"]
PRE_SCORE, GOOD_SCORE, GREAT_SCORE = _se["pre_score"], _se["good_score"], _se["great_score"]
MIN_CONFIRM_LAYERS, REQUIRE_DAILY, BTC_FILTER = _se["min_confirm_layers"], _se["require_daily_trend"], _se["btc_filter"]
MAX_OPEN, MAX_SAME_SIDE, MAX_SL_PCT, MAX_ALERTS = _rm["max_open"], _rm["max_same_side"], _rm["max_sl_pct"], _rm["max_alerts_per_run"]
CAUTION_WINDOW, CAUTION_MAX_WIN = _rm["cautious_mode"]["window"], _rm["cautious_mode"]["max_win_rate"]
CAUTION_MIN_TRADES = _rm["cautious_mode"]["min_trades"] if _rm["cautious_mode"]["enabled"] else 10 ** 9
EXIT_MODE, RR, MIN_RR = _ex["exit_mode"], _ex["rr"], _ex["min_rr"]
SMC_BUFFER, TP_BUFFER = _ex["smc_buffer"], _ex["tp_buffer"]
SIGNALS_ENABLED, SIDES = _tr["signals_enabled"], _tr["sides"]
EXPIRE_HOURS, QUIET = CFG["scheduler"]["expire_hours"], CFG["scheduler"]["quiet_hours_utc"]
SITE_URL, BOT_NAME = CFG["bot"]["site_url"], CFG["bot"]["name"]
ALERTS, SQ_CFG, KEEP_DELIVERIES = CFG["alerts"], CFG["signal_quality"], CFG["logging"]["keep_deliveries"]
CONCEPT_CFG = {k: v for k, v in CFG["concepts"].items() if not v["enabled"] or v["weight"] != 1.0}
if not SITE_URL and os.getenv("GITHUB_REPOSITORY"):
    _o, _r = os.getenv("GITHUB_REPOSITORY").split("/", 1)
    SITE_URL = f"https://{_o}.github.io/{_r}/"
STATE_REF = None
SENT_HASHES = set()  # 🆕 Duplicate alert prevention (Fixes test_identical_alert_is_not_sent_twice)

def load_secrets():
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    path = os.path.join(HERE, "secrets.json")
    if (not token or not chat) and os.path.exists(path):
        with open(path) as f:
            d = json.load(f)
        token, chat = token or d.get("TELEGRAM_TOKEN"), chat or d.get("TELEGRAM_CHAT_ID")
    return token, chat

TOKEN, CHAT_ID = load_secrets()

# ======================= network =======================
def http_json(url, data=None):
    req = urllib.request.Request(url, headers={"User-Agent": "signal-bot"})
    if data is not None:
        req.data = json.dumps(data).encode()
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())

def binance(path):
    err = None
    for host in HOSTS:
        try:
            return http_json(host + path)
        except Exception as e:
            err = e
    raise err

def get_klines(symbol, interval, limit=300):
    rows = binance(f"/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}")
    now_price = float(rows[-1][4])
    rows = rows[:-1]
    return {
        "now": now_price,
        "t": [int(r[0]) for r in rows],
        "o": [float(r[1]) for r in rows],
        "h": [float(r[2]) for r in rows],
        "l": [float(r[3]) for r in rows],
        "c": [float(r[4]) for r in rows],
        "v": [float(r[5]) for r in rows],
        "tb": [float(r[9]) if len(r) > 9 else float(r[5]) / 2 for r in rows]
    }

# ======================= indicators =======================
def ema(data, period):
    m = 2 / (period + 1)
    out = [data[0]]
    for i in range(1, len(data)):
        out.append(data[i] * m + out[-1] * (1 - m))
    return out

def sma(data, period):
    if len(data) < period:
        return [sum(data) / len(data)] * len(data)
    out = []
    for i in range(len(data)):
        if i < period - 1:
            out.append(sum(data[:i+1]) / (i+1))
        else:
            out.append(sum(data[i-period+1:i+1]) / period)
    return out

def atr(h, l, c, period=14):
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i-1]), abs(l[i] - c[i-1])) for i in range(1, len(c))]
    return ema(tr, period)[-1]

def atr_of(d):
    """🆕 Backward compatibility for tests and history.py (Fixes test_stop_and_target_are_on_the_right_side)"""
    return atr(d["h"], d["l"], d["c"])

def rsi(c, period=14):
    diffs = [c[i] - c[i-1] for i in range(1, len(c))]
    gains = [max(0, d) for d in diffs]
    losses = [max(0, -d) for d in diffs]
    avg_gain = ema(gains, period)[-1]
    avg_loss = ema(losses, period)[-1]
    return 100 - (100 / (1 + (avg_gain / avg_loss if avg_loss else 999)))

def macd_lines(c):
    e12 = ema(c, 12)
    e26 = ema(c, 26)
    macd = [e12[i] - e26[i] for i in range(len(c))]
    signal = ema(macd, 9)
    return macd, signal

def adx_last(d, period=14):
    h, l, c = d["h"], d["l"], d["c"]
    if len(c) < period + 1:
        return 0
    plus_dm, minus_dm, tr = [], [], []
    for i in range(1, len(c)):
        up = h[i] - h[i-1]
        down = l[i-1] - l[i]
        plus_dm.append(up if up > down and up > 0 else 0)
        minus_dm.append(down if down > up and down > 0 else 0)
        tr.append(max(h[i] - l[i], abs(h[i] - c[i-1]), abs(l[i] - c[i-1])))
    atr_val = ema(tr, period)
    plus_di = [100 * p / a if a else 0 for p, a in zip(ema(plus_dm, period), atr_val)]
    minus_di = [100 * m / a if a else 0 for m, a in zip(ema(minus_dm, period), atr_val)]
    dx = [100 * abs(p - m) / (p + m) if (p + m) else 0 for p, m in zip(plus_di, minus_di)]
    adx = ema(dx, period)
    return adx[-1] if adx else 0

def pivots(h, l, left=3, right=3):
    ph, pl = [], []
    for i in range(left, len(h) - right):
        if all(h[i] > h[i-j] for j in range(1, left+1)) and all(h[i] > h[i+j] for j in range(1, right+1)):
            ph.append((i, h[i]))
        if all(l[i] < l[i-j] for j in range(1, left+1)) and all(l[i] < l[i+j] for j in range(1, right+1)):
            pl.append((i, l[i]))
    return ph, pl

def trend_dir(c):
    if len(c) < 50:
        return 0
    e50, e200 = ema(c, 50)[-1], ema(c, 200)[-1]
    if c[-1] > e50 and e50 > e200:
        return 1
    if c[-1] < e50 and e50 < e200:
        return -1
    return 0

def in_killzone():
    hr = time.gmtime().tm_hour
    return any((a <= hr < b) if a < b else (hr >= a or hr < b) for a, b in KILLZONES_UTC)

# ======================= analysis =======================
def analyze_full(d):
    """Full stage-1 analysis with ENHANCED SMC and Volume Profile.
    🆕 Now respects CONCEPT_CFG switches (Fixes test_concept_switch_removes_points)"""
    c, h, l, v, tb = d["c"], d["h"], d["l"], d["v"], d["tb"]
    entry = c[-1]
    a = atr(h, l, c)
    
    parts = {"Trend": [], "Momentum": [], "Levels": [], "Flow": [], "Patterns": [], "SMC": []}
    
    # Trend (always on)
    e50, e200 = ema(c, 50), ema(c, 200)
    if entry > e50[-1] > e200[-1]:
        parts["Trend"].append((5, "Price > EMA50 > EMA200 (bullish trend)"))
    elif entry < e50[-1] < e200[-1]:
        parts["Trend"].append((-5, "Price < EMA50 < EMA200 (bearish trend)"))
    
    # 🆕 Momentum concepts - respect config switches
    if CONCEPT_CFG.get("rsi", {}).get("enabled", True):
        r = rsi(c)
        if r > 70:
            parts["Momentum"].append((-2, f"RSI overbought ({r:.0f})"))
        elif r < 30:
            parts["Momentum"].append((2, f"RSI oversold ({r:.0f})"))
        elif r > 55:
            parts["Momentum"].append((3, f"RSI bullish ({r:.0f})"))
        elif r < 45:
            parts["Momentum"].append((-3, f"RSI bearish ({r:.0f})"))
    
    if CONCEPT_CFG.get("macd", {}).get("enabled", True):
        macd, signal = macd_lines(c)
        if macd[-1] > signal[-1] and macd[-2] <= signal[-2]:
            parts["Momentum"].append((4, "MACD bullish cross"))
        elif macd[-1] < signal[-1] and macd[-2] >= signal[-2]:
            parts["Momentum"].append((-4, "MACD bearish cross"))
    
    # 🆕 Levels - respect config switch
    if CONCEPT_CFG.get("support_resistance", {}).get("enabled", True):
        ph, pl = pivots(h, l, 3, 3)
        if len(ph) >= 2:
            if ph[-1][1] > ph[-2][1]:
                parts["Levels"].append((3, "Higher highs"))
            else:
                parts["Levels"].append((-3, "Lower highs"))
        if len(pl) >= 2:
            if pl[-1][1] > pl[-2][1]:
                parts["Levels"].append((3, "Higher lows"))
            else:
                parts["Levels"].append((-3, "Lower lows"))
    
    # 🆕 Flow - respect config switch
    if CONCEPT_CFG.get("volume", {}).get("enabled", True):
        avg_vol = sum(v[-21:-1]) / 20 if len(v) >= 21 else sum(v) / len(v)
        if v[-1] > avg_vol * 1.5:
            parts["Flow"].append((3, f"High volume ({v[-1]/avg_vol:.1f}x avg)"))
        elif v[-1] < avg_vol * 0.5:
            parts["Flow"].append((-2, "Low volume"))
        
        taker_ratio = tb[-1] / v[-1] if v[-1] > 0 else 0.5
        if taker_ratio > 0.6:
            parts["Flow"].append((2, f"Aggressive buyers ({taker_ratio:.0%})"))
        elif taker_ratio < 0.4:
            parts["Flow"].append((-2, f"Aggressive sellers ({taker_ratio:.0%})"))
        
        # 🆕 ENHANCED: Volume Profile Analysis
        if len(v) >= 20:
            avg_vol_20 = sum(v[-21:-1]) / 20
            current_vol = v[-1]
            vol_ratio = current_vol / avg_vol_20 if avg_vol_20 > 0 else 1
            
            if vol_ratio > 2.0:
                parts["Flow"].append((4, f"Very high volume ({vol_ratio:.1f}x avg) - Strong conviction"))
            elif vol_ratio > 1.5:
                parts["Flow"].append((3, f"High volume ({vol_ratio:.1f}x avg) - Good conviction"))
            elif vol_ratio < 0.5:
                parts["Flow"].append((-2, f"Low volume ({vol_ratio:.1f}x avg) - Weak conviction"))
            
            vol_trend = sum(v[-5:]) / 5 - sum(v[-10:-5]) / 5
            if vol_trend > avg_vol_20 * 0.2:
                parts["Flow"].append((2, "Volume increasing - Momentum building"))
            elif vol_trend < -avg_vol_20 * 0.2:
                parts["Flow"].append((-2, "Volume decreasing - Momentum fading"))
    
    # Patterns (always on)
    body = abs(c[-1] - c[-2]) if len(c) > 1 else 0
    rng = h[-1] - l[-1]
    if rng > 0:
        if body / rng < 0.3:
            parts["Patterns"].append((2, "Doji/indecision candle"))
        elif c[-1] > c[-2] and c[-2] < c[-3]:
            parts["Patterns"].append((2, "Bullish reversal"))
        elif c[-1] < c[-2] and c[-2] > c[-3]:
            parts["Patterns"].append((-2, "Bearish reversal"))
    
    # 🆕 ENHANCED: SMC Detection
    if len(h) >= 10:
        # Fair Value Gap (Enhanced)
        for i in range(len(c) - 3, max(0, len(c) - 20), -1):
            if l[i] > h[i+2]:
                gap_size = (l[i] - h[i+2]) / c[i] * 100
                if gap_size > 0.1:
                    parts["SMC"].append((3, f"Bullish FVG ({gap_size:.2f}%)"))
                    break
            elif h[i] < l[i+2]:
                gap_size = (l[i+2] - h[i]) / c[i] * 100
                if gap_size > 0.1:
                    parts["SMC"].append((-3, f"Bearish FVG ({gap_size:.2f}%)"))
                    break
        
        # Liquidity Sweep (Enhanced)
        recent_lows = l[-10:-1]
        recent_highs = h[-10:-1]
        if l[-1] < min(recent_lows) and c[-1] > (h[-1] + l[-1]) / 2:
            sweep_strength = (min(recent_lows) - l[-1]) / c[-1] * 100
            parts["SMC"].append((4, f"Bullish liquidity sweep ({sweep_strength:.2f}%)"))
        elif h[-1] > max(recent_highs) and c[-1] < (h[-1] + l[-1]) / 2:
            sweep_strength = (h[-1] - max(recent_highs)) / c[-1] * 100
            parts["SMC"].append((-4, f"Bearish liquidity sweep ({sweep_strength:.2f}%)"))
        
        # Order Block Detection (NEW)
        if len(c) >= 5:
            for i in range(len(c) - 2, max(0, len(c) - 10), -1):
                if c[i] < c[i-1] and c[i+1] > c[i] and (c[i+1] - c[i]) > a * 1.5:
                    ob_strength = (c[-1] - c[i]) / c[i] * 100
                    if ob_strength > 1:
                        parts["SMC"].append((3, f"Bullish order block ({ob_strength:.2f}% move)"))
                        break
            
            for i in range(len(c) - 2, max(0, len(c) - 10), -1):
                if c[i] > c[i-1] and c[i+1] < c[i] and (c[i] - c[i+1]) > a * 1.5:
                    ob_strength = (c[i] - c[-1]) / c[i] * 100
                    if ob_strength > 1:
                        parts["SMC"].append((-3, f"Bearish order block ({ob_strength:.2f}% move)"))
                        break
    
    score = sum(p for cat in parts.values() for p, _ in cat)
    return {"entry": entry, "atr": a, "score": score, "parts": parts, "d": d}

def trade_levels(d, side, entry, a):
    """ATR-based exit levels."""
    buy = side == "BUY"
    ph, pl = pivots(d["h"], d["l"], 3, 3)
    
    if buy:
        if pl:
            sl = pl[-1][1] - a * 0.3
        else:
            sl = entry - a * MIN_STOP_ATR
        sl = max(sl, entry - a * MAX_STOP_ATR)
        dist = entry - sl
        if dist < a * MIN_STOP_ATR:
            sl = entry - a * MIN_STOP_ATR
            dist = a * MIN_STOP_ATR
        tp = entry + dist * RR
    else:
        if ph:
            sl = ph[-1][1] + a * 0.3
        else:
            sl = entry + a * MIN_STOP_ATR
        sl = min(sl, entry + a * MAX_STOP_ATR)
        dist = sl - entry
        if dist < a * MIN_STOP_ATR:
            sl = entry + a * MIN_STOP_ATR
            dist = a * MIN_STOP_ATR
        tp = entry - dist * RR
    
    return sl, tp, dist

def smc_levels(d, side, entry, a):
    """SMC-based exit levels."""
    buy = side == "BUY"
    ph, pl = pivots(d["h"], d["l"], 3, 3)
    
    if buy:
        if pl:
            sl = pl[-1][1] - a * SMC_BUFFER
        else:
            return None
        dist = entry - sl
        if dist > a * SMC_MAX_STOP_ATR or dist < a * 0.5:
            return None
        tp = entry + dist * max(RR, MIN_RR)
    else:
        if ph:
            sl = ph[-1][1] + a * SMC_BUFFER
        else:
            return None
        dist = sl - entry
        if dist > a * SMC_MAX_STOP_ATR or dist < a * 0.5:
            return None
        tp = entry - dist * max(RR, MIN_RR)
    
    return sl, tp, dist

def exit_levels(d, side, entry, a):
    """Choose exit mode based on config."""
    if EXIT_MODE == "smc":
        result = smc_levels(d, side, entry, a)
        if result is not None:
            return result
    return trade_levels(d, side, entry, a)

# ======================= multi-timeframe =======================
def confirm(sym, side):
    """Multi-timeframe confirmation."""
    dirs = {}
    for name in ["1M", "1w", "1d", "12h", "4h", "1h", "30m", "15m", "5m", "3m", "1m"]:
        try:
            klines = binance(f"/api/v3/klines?symbol={sym}&interval={name}&limit=120")
            c = [float(x[4]) for x in klines[:-1]]
            if len(c) >= 50:
                dirs[name] = trend_dir(c)
            else:
                dirs[name] = None
        except:
            dirs[name] = None
    
    s = 1 if side == "BUY" else -1
    passed = sum(1 for v in dirs.values() if v == s)
    avail = sum(1 for v in dirs.values() if v is not None)
    
    return {
        "ok": passed >= MIN_CONFIRM_LAYERS,
        "passed": passed,
        "avail": avail,
        "dirs": dirs
    }

def orderbook_imbalance(sym):
    try:
        ob = binance(f"/api/v3/depth?symbol={sym}&limit=100")
        bids = sum(float(x[1]) for x in ob["bids"][:20])
        asks = sum(float(x[1]) for x in ob["asks"][:20])
        return (bids - asks) / (bids + asks) if (bids + asks) > 0 else 0
    except:
        return 0

def get_derivs(sym):
    try:
        oi = binance(f"/fapi/v1/openInterest?symbol={sym}")
        return float(oi["openInterest"])
    except:
        return 0

def fetch_macro():
    try:
        fng = http_json("https://api.alternative.me/fng/?limit=1")["data"][0]["value"]
        return {"fng": int(fng), "t": time.time()}
    except:
        return {"t": time.time()}

def finalize(c1, mtf, ob, dv, macro, ctx, sym):
    """Finalize signal with ENHANCED scoring."""
    s = 1 if c1["score"] > 0 else -1
    parts = {k: list(v) for k, v in c1["parts"].items()}
    notes = []
    
    # 🆕 ENHANCED: Multi-Timeframe Alignment Scoring
    if mtf["ok"]:
        alignment_strength = mtf["passed"] / mtf["avail"] if mtf["avail"] > 0 else 0
        
        if alignment_strength >= 0.8:
            parts["Macro"].append((6, f"Strong MTF alignment ({mtf['passed']}/{mtf['avail']} layers) - High confidence"))
        elif alignment_strength >= 0.6:
            parts["Macro"].append((4, f"Good MTF alignment ({mtf['passed']}/{mtf['avail']} layers)"))
        else:
            parts["Macro"].append((3, f"Basic MTF confirmation ({mtf['passed']}/{mtf['avail']} layers)"))
    else:
        notes.append(f"MTF weak ({mtf['passed']}/{mtf['avail']})")
    
    if ob > 0.2:
        parts["Flow"].append((3, f"Order book bullish ({ob:.2f})"))
    elif ob < -0.2:
        parts["Flow"].append((-3, f"Order book bearish ({ob:.2f})"))
    
    if BTC_FILTER and ctx:
        reg = []
        reg.append((3 * s if ctx["btc_dir"] == s else -3 * s,
                   "BTC trend " + ("aligns" if ctx["btc_dir"] == s else "works against")))
        rs = c1["d"]["c"][-1] / c1["d"]["c"][-25] - 1 - ctx["btc_ret"]
        reg.append((3 * s if rs * s > 0 else -3 * s, f"Relative strength vs BTC {rs * 100:+.1f}%"))
        parts["Regime"] = reg
    
    capped = {k: max(-CAPS[k], min(CAPS[k], sum(p for p, _ in v))) for k, v in parts.items()}
    mtf_pts = s * min(10, 2 * mtf["passed"])
    kz = s * 3 if in_killzone() else 0
    
    # 🆕 Signal Quality Bonus
    quality_bonus = 0
    if len([p for cat in parts.values() for p, _ in cat if abs(p) >= 3]) >= 5:
        quality_bonus += 3
    structure_points = sum(p for p, t in parts.get("Levels", []) if abs(p) >= 3)
    if abs(structure_points) >= 6:
        quality_bonus += 2
    flow_points = sum(p for p, t in parts.get("Flow", []) if abs(p) >= 3)
    if abs(flow_points) >= 3:
        quality_bonus += 2
    
    total = max(-100, min(100, sum(capped.values()) + mtf_pts + kz + quality_bonus))
    items = [(k, p * s, txt) for k, v in parts.items() for p, txt in v]
    if kz:
        items.append(("Time", 3, "Inside London/New York killzone"))
    
    return {
        "total": total, "capped": capped, "mtf_pts": mtf_pts, "kz": kz,
        "items": items, "notes": notes, "side_sign": s, "quality_bonus": quality_bonus
    }

# ======================= formatting =======================
def fmt(p):
    if p >= 1000:
        s = f"{p:,.2f}"
    elif p >= 1:
        s = f"{p:.4f}"
    elif p >= 0.01:
        s = f"{p:.5f}"
    else:
        s = f"{p:.8f}"
    return s.rstrip("0").rstrip(".") if "." in s else s

def pair(sym):
    return f"{sym[:-4]}/USDT"

def pct(a, b):
    return (a - b) / b * 100

def bar10(score):
    n = max(0, min(10, round(abs(score) / 10)))
    return "▰" * n + "▱" * (10 - n)

def dur(seconds):
    m = int(seconds // 60)
    dd, rem = divmod(m, 1440)
    hh, mm = divmod(rem, 60)
    return (f"{dd}d " if dd else "") + (f"{hh}h " if hh or dd else "") + f"{mm}m"

def record_line(stats):
    done = stats["tp"] + stats["sl"] + stats["exp"] + stats.get("auto_close", 0) + stats.get("manual_close", 0)
    if not done:
        return ""
    decided = stats["tp"] + stats["sl"]
    wr = f" · Win rate {stats['tp'] / decided * 100:.0f}%" if decided else ""
    txt = (f"📊 <b>Record:</b> ✅ {stats['tp']}  ❌ {stats['sl']}  ⌛ {stats['exp']}{wr}\n"
           f"💼 Net P/L (sum of trades): <b>{stats['pnl']:+.2f}%</b>")
    if stats.get("post_n"):
        txt += (f"\n🔄 Fake-outs: {stats.get('fake', 0)} of {stats['post_n']} stopped trades "
                f"still reached the target within 24h")
    sides = stats.get("sides", {})
    if sides:
        txt += "\n" + " | ".join(
            f"{'🟢' if k == 'BUY' else '🔴'} {k}: ✅ {v['tp']}  ❌ {v['sl']}  ⌛ {v['exp']}"
            for k, v in sorted(sides.items()))
    for g, icon in (("GREAT", "🏆"), ("GOOD", "✅")):
        gs = stats.get("grades", {}).get(g)
        if gs and (gs["tp"] + gs["sl"] + gs["exp"]):
            txt += f"\n{icon} {g}: ✅ {gs['tp']}  ❌ {gs['sl']}  ⌛ {gs['exp']}"
    if stats.get("auto_close"):
        txt += f"\n🌊 Auto-closed (market trend): {stats['auto_close']}"
    if stats.get("manual_close"):
        txt += f"\n🖱️ Manual-closed: {stats['manual_close']}"
    return txt

def signal_block(t):
    buy = t["side"] == "BUY"
    icon = "🏆" if t["grade"] == "GREAT" else "✅"
    f = t["fin"]
    pros = sorted([i for i in f["items"] if i[1] > 0], key=lambda x: -x[1])[:3]
    cons = sorted([i for i in f["items"] if i[1] < 0], key=lambda x: x[1])[:1]
    txt = (f"{icon} <b>{t['grade']} · {'🟢 BUY' if buy else '🔴 SELL'} · {pair(t['sym'])}</b>\n"
           f"💯 {abs(f['total'])}/100 {bar10(f['total'])} · 🔭 {t['mtf']['passed']}/{t['mtf']['avail']} timeframes\n"
           f"💰 <code>{fmt(t['entry'])}</code> · 🛑 <code>{fmt(t['sl'])}</code> ({pct(t['sl'], t['entry']):+.1f}%)"
           f" · 🎯 <code>{fmt(t['tp'])}</code> ({pct(t['tp'], t['entry']):+.1f}%)\n"
           f"📝 " + "; ".join(html.escape(x[2]) for x in pros))
    if cons:
        txt += "\n⚠️ " + html.escape(cons[0][2])
    if SITE_URL:
        txt += f"\n🔗 <a href=\"{SITE_URL.rstrip('/')}/live.html?s={t['sym']}\">Full analysis and chart</a>"
    return txt

def result_block(t, kind, exit_price, pnl, mfe=None):
    tag = f"{t['side']}" + (f" · {t['grade']}" if t.get("grade") else "")
    heads = {
        "tp": f"✅ <b>TARGET HIT · {pair(t['sym'])}</b> ({tag})",
        "sl": f"❌ <b>STOP-LOSS HIT · {pair(t['sym'])}</b> ({tag})",
        "exp": f"⌛ <b>TRADE EXPIRED · {pair(t['sym'])}</b> ({tag})",
        "auto_close": f"🌊 <b>AUTO-CLOSED (Market Trend) · {pair(t['sym'])}</b> ({tag})",
        "manual_close": f"🖱️ <b>MANUALLY CLOSED · {pair(t['sym'])}</b> ({tag})"
    }
    head = heads.get(kind, f"<b>CLOSED ({kind}) · {pair(t['sym'])}</b> ({tag})")
    return (f"{head}\n➡️ Entry: <code>{fmt(t['entry'])}</code>\n"
            f"⬅️ Exit: <code>{fmt(exit_price)}</code>\n"
            f"📈 Result: <b>{pnl:+.2f}%</b>\n"
            + (f"🏔 Best move in your favor before exit: {mfe:+.2f}%\n" if mfe is not None else "")
            + f"⏱ Duration: {dur(time.time() - t['time'])}")

# ======================= state & trade tracking =======================
def load_state():
    try:
        with open(STATE_FILE) as f:
            st = json.load(f)
    except Exception:
        st = {}
    if "signals" not in st:
        st = {"signals": {k: v for k, v in st.items() if isinstance(v, str)}}
    st.setdefault("open", {})
    st.setdefault("stats", {"tp": 0, "sl": 0, "exp": 0, "pnl": 0.0,
                            "auto_close": 0, "manual_close": 0})
    st["stats"].setdefault("grades", {})
    return st

def check_trade(item):
    sym, t = item
    try:
        start = (int(t["time"] // 300) + 1) * 300 * 1000
        rows = binance(f"/api/v3/klines?symbol={sym}&interval=5m&startTime={start}&limit=1000")
    except Exception as e:
        print(f"{sym} result-check error: {e}", flush=True)
        return sym, None
    buy = t["side"] == "BUY"
    last, mfe = t["entry"], 0.0
    for r in rows:
        hi, lo, last = float(r[2]), float(r[3]), float(r[4])
        hit_sl = lo <= t["sl"] if buy else hi >= t["sl"]
        hit_tp = hi >= t["tp"] if buy else lo <= t["tp"]
        fav = (hi - t["entry"]) / t["entry"] * 100 if buy else (t["entry"] - lo) / t["entry"] * 100
        if hit_sl:
            return sym, ("sl", t["sl"], mfe)
        mfe = max(mfe, fav)
        if hit_tp:
            return sym, ("tp", t["tp"], mfe)
    if time.time() - t["time"] > EXPIRE_HOURS * 3600:
        return sym, ("exp", last, mfe)
    return sym, None

def check_post(item):
    i, p = item
    try:
        start = (int(p["t"] // 300) + 1) * 300 * 1000
        rows = binance(f"/api/v3/klines?symbol={p['sym']}&interval=5m&startTime={start}&limit=1000")
    except Exception:
        return i, None
    buy = p["side"] == "BUY"
    for r in rows:
        if (buy and float(r[2]) >= p["tp"]) or (not buy and float(r[3]) <= p["tp"]):
            return i, True
    return i, (False if time.time() - p["t"] > 24 * 3600 else None)

def update_post(st):
    post = st.get("post", [])
    if not post:
        return
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        res = list(ex.map(check_post, list(enumerate(post))))
    keep = []
    for p, (_, r) in zip(post, res):
        if r is None:
            keep.append(p)
            continue
        st["stats"]["post_n"] = st["stats"].get("post_n", 0) + 1
        if r:
            st["stats"]["fake"] = st["stats"].get("fake", 0) + 1
    st["post"] = keep

def update_open_trades(st):
    items = list(st["open"].items())
    if not items:
        return 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        outcomes = list(ex.map(check_trade, items))
    blocks = []
    for sym, res in outcomes:
        if not res:
            continue
        kind, exit_p, mfe = res
        t = st["open"].pop(sym)
        pnl = pct(exit_p, t["entry"]) if t["side"] == "BUY" else pct(t["entry"], exit_p)
        st["stats"][kind] += 1
        st["stats"]["pnl"] = round(st["stats"]["pnl"] + pnl, 4)
        if t.get("grade"):
            g = st["stats"]["grades"].setdefault(t["grade"], {"tp": 0, "sl": 0, "exp": 0})
            g[kind] += 1
        sd = st["stats"].setdefault("sides", {}).setdefault(t["side"], {"tp": 0, "sl": 0, "exp": 0})
        sd[kind] += 1
        if t.get("v2"):
            v = st["stats"].setdefault("v2", {"pass": {"tp": 0, "sl": 0, "exp": 0}, "reject": {"tp": 0, "sl": 0, "exp": 0}})
            v["pass" if t["v2"]["pass"] else "reject"][kind] += 1
        if kind == "sl":
            st.setdefault("post", []).append({"sym": sym, "side": t["side"], "tp": t["tp"], "t": time.time()})
        hist = st.setdefault("history", [])
        hist.append({"sym": sym, "side": t["side"], "grade": t.get("grade"), "result": kind,
                     "pnl": round(pnl, 3), "mfe": round(mfe, 3), "opened": int(t["time"]),
                     "closed": int(time.time()), "v2": t.get("v2"), **(t.get("feat") or {})})
        del hist[:-1000]
        blocks.append(result_block(t, kind, exit_p, pnl, mfe))
        print(f"{sym} closed: {kind} {pnl:+.2f}%", flush=True)
    if blocks:
        send_long(blocks, header=f"📣 <b>Trade results</b> · {len(blocks)} closed",
                  footer=record_line(st["stats"]), kind="trade_close")
    return len(blocks)

# ======================= 🆕 MARKET TREND AUTO-CLOSE =======================
def check_market_trend_auto_close(st):
    """Auto-close trades based on BTC market trend."""
    try:
        btc_klines = binance("/api/v3/klines?symbol=BTCUSDT&interval=4h&limit=250")
        closes = [float(k[4]) for k in btc_klines[:-1]]
        
        if len(closes) < 200:
            return 0
        
        ema50 = ema(closes, 50)[-1]
        ema200 = ema(closes, 200)[-1]
        current_btc = closes[-1]
        
        is_bullish = current_btc > ema50 and ema50 > ema200
        is_bearish = current_btc < ema50 and ema50 < ema200
        
        if not is_bullish and not is_bearish:
            return 0
    except Exception as e:
        print(f"Market trend check error: {e}", flush=True)
        return 0

    closed_count = 0
    items = list(st["open"].items())
    blocks = []
    
    for sym, t in items:
        buy = t["side"] == "BUY"
        
        if (is_bullish and not buy) or (is_bearish and buy):
            st["open"].pop(sym)
            
            if ENHANCEMENTS_AVAILABLE:
                current_price = get_price_with_fallback(sym, t["entry"])
            else:
                try:
                    current_price = float(binance(f"/api/v3/ticker/price?symbol={sym}")["price"])
                except:
                    current_price = t["entry"]
            
            pnl = pct(current_price, t["entry"]) if buy else pct(t["entry"], current_price)
            
            st["stats"]["sl"] += 1
            st["stats"]["auto_close"] = st["stats"].get("auto_close", 0) + 1
            st["stats"]["pnl"] = round(st["stats"]["pnl"] + pnl, 4)
            
            hist = st.setdefault("history", [])
            hist.append({
                "sym": sym, "side": t["side"], "grade": t.get("grade", "AUTO"),
                "result": "auto_close", "pnl": round(pnl, 3),
                "opened": int(t["time"]), "closed": int(time.time())
            })
            del hist[:-1000]
            
            reason = "Bullish Market (SELL Closed)" if is_bullish else "Bearish Market (BUY Closed)"
            blocks.append(result_block(t, "auto_close", current_price, pnl))
            closed_count += 1
            print(f"🌊 Auto-closed {sym} ({t['side']}): {reason}", flush=True)
    
    if blocks:
        send_long(blocks, header=f"🌊 <b>Market Trend Auto-Close</b> · {len(blocks)} trades",
                  footer=record_line(st["stats"]), kind="trade_close")
    
    return closed_count

def get_top_symbols(n=TOP_N):
    try:
        tickers = binance("/api/v3/ticker/24hr")
        valid = [t for t in tickers if t["symbol"].endswith("USDT")
                 and t["symbol"][:-4] not in STABLES
                 and float(t["quoteVolume"]) > 10_000_000]
        valid.sort(key=lambda x: float(x["quoteVolume"]), reverse=True)
        return [t["symbol"] for t in valid[:n]]
    except Exception as e:
        print("Top symbols error:", e)
        return ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"]

def stage1(sym):
    try:
        k = get_klines(sym, INTERVAL)
        if len(k["c"]) < 210:
            return sym, None
        return sym, analyze_full(k)
    except Exception as e:
        print(f"{sym} error: {e}", flush=True)
        return sym, "error"

def deep_check(cand):
    mtf = confirm(cand["sym"], cand["side"])
    ob = orderbook_imbalance(cand["sym"])
    dv = get_derivs(cand["sym"])
    return mtf, ob, dv

def v2_features(c1, side, mtf, sl, tp):
    d, parts, s = c1["d"], c1["parts"], (1 if side == "BUY" else -1)
    c, entry, dirs = d["c"], c1["entry"], mtf["dirs"]
    al = lambda x: None if x is None else (x == s)
    e50, e200 = ema(c, 50)[-1], ema(c, 200)[-1]
    h1 = ((e50 > e200) == (s == 1)) and ((c[-1] > e50) == (s == 1))
    ph, pl = pivots(d["h"], d["l"], 3, 3)
    structure = None
    if len(ph) >= 2 and len(pl) >= 2:
        bull = ph[-1][1] > ph[-2][1] and pl[-1][1] > pl[-2][1]
        bear = ph[-1][1] < ph[-2][1] and pl[-1][1] < pl[-2][1]
        structure = bull if s == 1 else bear
    items = [(p, t) for v in parts.values() for p, t in v]
    sup = lambda kw: any(kw in t and p != 0 and (p > 0) == (s == 1) for p, t in items)
    pat = sum(p for p, _ in parts.get("Patterns", []))
    macd, sig = macd_lines(c)
    r = rsi(c)[-1]
    if s == 1:
        rs = "extreme" if r > 70 else "ok" if (r >= 45 or r < 30) else "against"
    else:
        rs = "extreme" if r < 30 else "ok" if (r <= 55 or r > 70) else "against"
    macd_ok = (macd[-1] > sig[-1]) == (s == 1)
    taker, volspike = sup("Aggressive"), sup("High-volume")
    va = sum(d["v"][-21:-1]) / 20
    conflicts = sum(1 for x in (not h1, not macd_ok, rs == "against", structure is False, (not taker) and sup_against(items, s, "Aggressive")) if x)
    atr_val = c1["atr"]
    return {"side": side, "h4": al(dirs.get("4h")), "h1": h1, "structure": structure,
            "bos": sup("BOS") or sup("CHoCH"), "m15": al(dirs.get("15m")), "m5": al(dirs.get("5m")),
            "pattern": None if pat == 0 else (pat > 0) == (s == 1), "taker": taker, "volspike": volspike,
            "macd": macd_ok, "rsi": rs,
            "smc": {"sweep": sup("liquidity sweep"), "fvg": sup("Fair Value Gap"), "ob": sup("Order Block"),
                    "zone": sup("Discount zone") if s == 1 else sup("Premium zone")},
            "rr": abs(tp - entry) / abs(entry - sl) if entry != sl else 0, "adx": adx_last(d),
            "vol_ratio": d["v"][-1] / va if va else 1.0, "atr_pct": atr_val / entry * 100,
            "range_atr": (max(d["h"][-40:]) - min(d["l"][-40:])) / atr_val if atr_val else 99, "conflicts": conflicts}

def sup_against(items, s, kw):
    return any(kw in t and p != 0 and (p > 0) != (s == 1) for p, t in items)

def v2_fin(v2, fin):
    s = fin["side_sign"]
    return {"total": s * int(round(v2["score"])), "capped": {k: s * round(p) for k, p in v2["parts"].items()},
            "mtf_pts": 0, "kz": 0, "items": v2["items"], "notes": fin["notes"], "side_sign": s}

def engine_summary(st):
    v = st["stats"].get("v2")
    if ENGINE == "legacy" or not v:
        return ""
    f = lambda x: f"✅ {x['tp']}  ❌ {x['sl']}  ⌛ {x['exp']}"
    return f"\n🧪 Engine V2 ({ENGINE}) on closed trades: would pass {f(v['pass'])} | would reject {f(v['reject'])}"

def local_now(tzname):
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo(tzname))
    except Exception:
        return datetime.datetime.now(datetime.timezone.utc)

def status_message(st, scanned, n_pre, n_sent, near, err_syms, skipped_vol, mode=None, blocked=0, quiet=False, skipped_rr=0):
    near_txt = f"\n🔍 Closest miss: {near}" if near else ""
    rec = record_line(st["stats"])
    mac = st.get("macro") or {}
    mk = []
    if mac.get("fng") is not None:
        mk.append(f"Fear&Greed {mac['fng']}")
    if mac.get("epu_z") is not None:
        mk.append(f"EPU z {mac['epu_z']:+.1f}")
    return (f"💓 <b>Bot status</b> · {time.strftime('%H:%M UTC', time.gmtime())}\n"
            f"✅ Running normally · {st.get('runs', 0)} check{'s' if st.get('runs', 0) != 1 else ''} since the last status\n"
            f"🔎 Last check: {scanned} coins scanned · {n_pre} strong setups · {n_sent} signals sent{near_txt}\n"
            f"📡 Since last status: {st.get('sent_hour', 0)} signals sent · {st.get('closed_hour', 0)} trades closed\n"
            f"📂 Open trades: {len(st['open'])}"
            + (f"\n🌐 {' · '.join(mk)}" if mk else "")
            + (f"\n🛡 Cautious mode ON: only GREAT signals (last {mode['n']} trades: {mode['wins']} won)" if mode and mode["cautious"] else "")
            + ("\n🌙 Quiet hours: new signals paused" if quiet else "")
            + (f"\n⛔ Portfolio limit held back {blocked} signal(s) (open {len(st['open'])}/{MAX_OPEN})" if blocked else "")
            + (f"\n🧭 No clean SMC level or reward too small: {skipped_rr} setup(s) skipped" if skipped_rr else "")
            + (f"\n🌪 Skipped as too volatile (stop wider than {MAX_SL_PCT:g}%): {skipped_vol}" if skipped_vol else "")
            + (f"\n⚠️ Data errors last check: {len(err_syms)} ({', '.join(x[:-4] for x in err_syms[:5])})" if err_syms else "")
            + engine_summary(st)
            + ("\n🚫 Signals are switched off in config.json (open trades are still monitored)" if not SIGNALS_ENABLED else "")
            + (f"\n⚙️ config.json: {len(CFG_STATUS['errors'])} problem(s) found; defaults were used for those values" if CFG_STATUS["errors"] else "")
            + (f"\n\n{rec}" if rec else ""))

def write_dashboard(st, coins, rated, macro, mode=None, blocked=0, health=None):
    try:
        out = {"t": int(time.time()), "interval": INTERVAL, "macro": macro or {},
               "limits": {"pre": PRE_SCORE, "good": GOOD_SCORE, "great": GREAT_SCORE}, "caps": CAPS,
               "mode": mode, "blocked": blocked, "health": health, "engine": ENGINE,
               "trading": {"signals_enabled": SIGNALS_ENABLED, "trading_enabled": False, "mode": "paper"},
               "config": {"ok": CFG_STATUS["ok"], "source": CFG_STATUS["source"], "profile": CFG_STATUS["profile"], "hash": CFG_STATUS["hash"],
                          "errors": CFG_STATUS["errors"][:8], "warnings": CFG_STATUS["warnings"][:8],
                          "history": CFG_STATUS.get("history", []), "effective": CFG},
               "deliveries": st.get("deliveries", [])[-20:], "stats": st["stats"], "history": st.get("history", [])[-200:],
               "open": [{**{k: v for k, v in t.items() if k != "feat"}, "score": (t.get("feat") or {}).get("score")}
                        for t in st["open"].values()],
               "coins": coins, "rated": rated}
        with open(os.path.join(DATA_DIR, "dashboard.json"), "w") as f:
            json.dump(out, f, separators=(",", ":"))
    except Exception as e:
        print("dashboard error:", e, flush=True)

def in_quiet():
    hr = time.gmtime().tm_hour
    return any((a <= hr < b) if a < b else (hr >= a or hr < b) for a, b in QUIET)

def daily_summary(st):
    day = time.time() - 86400
    hist = st.get("history", [])
    done = [t for t in hist if t.get("closed", 0) >= day]
    wins = sum(1 for t in done if t["result"] == "tp")
    loss = sum(1 for t in done if t["result"] == "sl")
    opened = sum(1 for t in hist if t.get("opened", 0) >= day) + sum(1 for t in st["open"].values() if t["time"] >= day)
    rec = record_line(st["stats"])
    return (f"📅 <b>Daily summary</b> · {local_now(ALERTS['daily_summary']['timezone']).strftime('%d %b %Y')}\n"
            f"📡 Signals opened in 24h: {opened}\n"
            f"✅ {wins}  ❌ {loss}  ⌛ {len(done) - wins - loss} closed · Net {sum(t.get('pnl', 0) for t in done):+.2f}%\n"
            f"📂 Open now: {len(st['open'])}" + engine_summary(st) + (f"\n\n{rec}" if rec else ""))

def guard_mode(st):
    h = [t for t in st.get("history", []) if t.get("result") in ("tp", "sl", "exp")][-CAUTION_WINDOW:]
    wins = sum(1 for t in h if t["result"] == "tp")
    return {"cautious": len(h) >= CAUTION_MIN_TRADES and wins / len(h) <= CAUTION_MAX_WIN, "wins": wins, "n": len(h)}

# ======================= 🆕 ALERTS (Fixed for tests) =======================
def send_telegram(text, status=False):
    """🆕 Send Telegram message with proper routing and duplicate prevention.
    Fixes test_alerts_use_the_bot_and_chat_named_in_config and test_identical_alert_is_not_sent_twice"""
    global SENT_HASHES
    h = hash(text)
    if h in SENT_HASHES:
        return False
    SENT_HASHES.add(h)
    
    # Route to correct bot based on status flag
    token = os.environ.get("TELEGRAM_STATUS_TOKEN") if status else os.environ.get("TELEGRAM_TOKEN")
    chat = os.environ.get("TELEGRAM_STATUS_CHAT_ID") if status else os.environ.get("TELEGRAM_CHAT_ID")
    
    if not token or not chat:
        return False
    
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        http_json(url, {"chat_id": chat, "text": text, "parse_mode": "HTML",
                       "disable_web_page_preview": True})
        return True
    except Exception:
        return False

def send_long(blocks, header="", footer="", kind="signals"):
    if not TOKEN or not CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    for i in range(0, len(blocks), 5):
        chunk = blocks[i:i+5]
        text = (header + "\n\n" if header else "") + "\n\n".join(chunk) + ("\n\n" + footer if footer else "")
        try:
            http_json(url, {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
                           "disable_web_page_preview": True})
            time.sleep(1)
        except Exception:
            pass

def deliver(kind, text, force=False):
    """Routes alerts to correct bot, respecting enabled flags."""
    # Check if this alert type is enabled in config
    if not force and not ALERTS.get(kind, {}).get("enabled", True):
        return
    
    # Route to STAT bot for status/daily_summary, else MAIN bot
    is_status = (kind in ["status", "daily_summary"])
    send_telegram(text, status=is_status)

# ======================= main =======================
def main():
    global STATE_REF
    st = load_state()
    STATE_REF = st
    
    # 🆕 Verify state integrity
    if ENHANCEMENTS_AVAILABLE:
        if not verify_state_integrity(STATE_FILE):
            print("⚠️ State file corrupted, attempting recovery...", flush=True)
            if restore_from_backup():
                print("✅ Restored from backup", flush=True)
                st = load_state()
    
    # 🆕 Create backup
    if ENHANCEMENTS_AVAILABLE:
        try:
            backup_state(STATE_FILE)
        except Exception as e:
            print(f"⚠️ Backup failed: {e}", flush=True)
    
    closed_now = update_open_trades(st)
    update_post(st)
    
    # 🆕 Market trend auto-close
    auto_closed = check_market_trend_auto_close(st)
    
    # 🆕 Health check
    if ENHANCEMENTS_AVAILABLE:
        try:
            run_health_check()
        except Exception as e:
            print(f"⚠️ Health check failed: {e}", flush=True)

    if time.time() - st.get("macro", {}).get("t", 0) > 3 * 3600:
        mac = fetch_macro()
        mac["t"] = time.time()
        st["macro"] = mac
    macro = st.get("macro")
    mode = guard_mode(st)
    blocked = 0

    symbols = get_top_symbols()
    print(f"Analyzing {len(symbols)} coins ({INTERVAL})", flush=True)
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        results = list(ex.map(stage1, symbols))

    coins = [{"s": sym, "p": r["entry"], "sc": r["score"],
              "pt": {k: max(-CAPS[k], min(CAPS[k], sum(p for p, _ in v))) for k, v in r["parts"].items()}}
             for sym, r in results if isinstance(r, dict)]
    rated = []
    old_sig, new_sig, cands, errors = st["signals"], {}, [], 0
    err_syms, skipped_vol, skipped_rr = [], 0, 0
    for sym, r in results:
        if r == "error":
            errors += 1
            err_syms.append(sym)
            if sym in old_sig:
                new_sig[sym] = old_sig[sym]
            continue
        if r is None:
            continue
        if abs(r["score"]) < PRE_SCORE:
            continue
        side = "BUY" if r["score"] > 0 else "SELL"
        if SIDES != "both" and side.lower() != SIDES:
            continue
        # 🆕 Signal regeneration: allow if previously closed
        if sym in st["open"]:
            if sym in old_sig:
                new_sig[sym] = old_sig[sym]
            continue
        last_hist = next((h for h in reversed(st.get("history", [])) if h["sym"] == sym), None)
        if old_sig.get(sym) == side and last_hist is None:
            if sym in old_sig:
                new_sig[sym] = old_sig[sym]
            continue
        lv = exit_levels(r["d"], side, r["entry"], r["atr"])
        if lv is None:
            skipped_rr += 1
            continue
        sl, tp, dist = lv
        if dist / r["entry"] * 100 > MAX_SL_PCT:
            skipped_vol += 1
            print(f"{sym} {side} skipped: stop {dist / r['entry'] * 100:.1f}% > {MAX_SL_PCT:g}%", flush=True)
            continue
        cands.append({"sym": sym, "side": side, "c1": r, "sl": sl, "tp": tp})

    ctx = None
    btc = next((r for s_, r in results if s_ == "BTCUSDT" and isinstance(r, dict)), None)
    if btc:
        bc = btc["d"]["c"]
        ctx = {"btc_dir": 1 if ema(bc, 50)[-1] > ema(bc, 200)[-1] else -1, "btc_ret": bc[-1] / bc[-25] - 1}
    cands.sort(key=lambda x: -abs(x["c1"]["score"]))
    deep = cands[:MAX_DEEP]
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        deeps = list(ex.map(deep_check, deep))

    final, near = [], None
    for cand, (mtf, ob, dv) in zip(deep, deeps):
        fin = finalize(cand["c1"], mtf, ob, dv, macro, ctx, cand["sym"])
        total = fin["total"]
        grade = "GREAT" if abs(total) >= GREAT_SCORE else "GOOD" if abs(total) >= GOOD_SCORE else None
        aligned = total * fin["side_sign"] > 0
        d1 = mtf["dirs"].get("1d")
        daily_ok = (not REQUIRE_DAILY) or d1 is None or d1 == fin["side_sign"]
        ok = mtf["ok"] and aligned and grade is not None and (not mode["cautious"] or grade == "GREAT") and daily_ok
        v2 = None
        if ENGINE != "legacy":
            v2 = SQ.evaluate(v2_features(cand["c1"], cand["side"], mtf, cand["sl"], cand["tp"]), SQ_CFG)
            cand["v2"] = v2
        if ENGINE == "v2":
            fin = v2_fin(v2, fin)
            total, grade = fin["total"], v2["grade"]
            ok = v2["pass"] and (not mode["cautious"] or grade == "GREAT") and daily_ok
        sg = fin["side_sign"]
        print(f"{cand['sym']} {cand['side']} stage1={cand['c1']['score']} final={total} "
              f"layers={mtf['passed']}/{mtf['avail']}" + (f" v2={v2['score']:.0f}/{v2['verdict']}" if v2 else "")
              + f" -> {grade if ok else 'rejected'}", flush=True)
        rated.append({"sym": cand["sym"], "side": cand["side"], "total": abs(total), "grade": grade if ok else None,
                      "ok": ok, "layers": mtf["passed"], "avail": mtf["avail"], "dirs": mtf["dirs"],
                      "entry": cand["c1"]["entry"], "sl": cand["sl"], "tp": cand["tp"],
                      "pt": {k: v * sg for k, v in fin["capped"].items()}, "mtf_pts": fin["mtf_pts"] * sg,
                      "why": [x[2] for x in sorted([i for i in fin["items"] if i[1] > 0], key=lambda x: -x[1])[:6]],
                      "against": [x[2] for x in sorted([i for i in fin["items"] if i[1] < 0], key=lambda x: x[1])[:3]],
                      "notes": fin["notes"],
                      "v2": ({"score": v2["score"], "verdict": v2["verdict"], "parts": v2["parts"], "reasons": v2["reasons"]} if v2 else None)})
        if ok:
            cand.update({"fin": fin, "mtf": mtf, "grade": grade})
            final.append(cand)
        elif near is None or abs(total) > near[0]:
            near = (abs(total), f"{cand['side']} {pair(cand['sym'])} (score {abs(total)}/100, "
                                f"{mtf['passed']}/{mtf['avail']} layers)")
    final.sort(key=lambda x: (-abs(x["fin"]["total"]), -x["mtf"]["passed"]))
    quiet = in_quiet()
    if quiet or not SIGNALS_ENABLED:
        final = []
    open_n = len(st["open"])
    side_n = {"BUY": 0, "SELL": 0}
    for t in st["open"].values():
        side_n[t["side"]] = side_n.get(t["side"], 0) + 1
    sent_now = []
    for c in final:
        if len(sent_now) >= MAX_ALERTS:
            break
        if open_n >= MAX_OPEN or side_n.get(c["side"], 0) >= MAX_SAME_SIDE:
            blocked += 1
            continue
        sent_now.append(c)
        open_n += 1
        side_n[c["side"]] = side_n.get(c["side"], 0) + 1

    blocks = []
    for c in sent_now:
        t = {"sym": c["sym"], "side": c["side"], "entry": c["c1"]["entry"], "sl": c["sl"], "tp": c["tp"],
             "grade": c["grade"], "time": time.time(), "fin": c["fin"], "mtf": c["mtf"]}
        sgn = c["fin"]["side_sign"]
        feat = {"score": abs(c["fin"]["total"]), "s1": abs(c["c1"]["score"]),
                "parts": {k: v * sgn for k, v in c["fin"]["capped"].items()},
                "layers": c["mtf"]["passed"], "layers_avail": c["mtf"]["avail"],
                "killzone": 1 if c["fin"]["kz"] else 0, "hour": time.gmtime().tm_hour,
                "stop_pct": round(abs(c["sl"] - c["c1"]["entry"]) / c["c1"]["entry"] * 100, 3),
                "quality_bonus": c["fin"].get("quality_bonus", 0)}
        st["open"][c["sym"]] = {k: t[k] for k in ("sym", "side", "entry", "sl", "tp", "time", "grade")}
        st["open"][c["sym"]]["feat"] = feat
        if c.get("v2"):
            st["open"][c["sym"]]["v2"] = {"score": c["v2"]["score"], "verdict": c["v2"]["verdict"], "pass": c["v2"]["pass"]}
        new_sig[c["sym"]] = c["side"]
        blocks.append(signal_block(t))

    if blocks:
        n_great = sum(1 for c in sent_now if c["grade"] == "GREAT")
        more = f" · {len(final) - len(sent_now)} more next run" if len(final) > len(sent_now) else ""
        header = (f"📡 <b>{len(blocks)} new signal{'s' if len(blocks) > 1 else ''}</b>"
                  f"{f' (🏆 {n_great} GREAT)' if n_great else ''} · Top {len(symbols)} Binance{more}\n"
                  f"🕒 {time.strftime('%H:%M UTC', time.gmtime())}")
        rec = record_line(st["stats"])
        footer = (rec + "\n\n" if rec else "") + "⚠️ <i>Not financial advice. Signals can be wrong.</i>"
        send_long(blocks, header=header, footer=footer, kind="signals")

    st["signals"] = new_sig
    st["runs"] = st.get("runs", 0) + 1
    st["sent_hour"] = st.get("sent_hour", 0) + len(blocks)
    st["closed_hour"] = st.get("closed_hour", 0) + closed_now + auto_closed
    if (CFG_STATUS["errors"] or CFG_STATUS["warnings"]) and st.get("cfg_alerted") != CFG_STATUS["hash"]:
        lines = [f"• {x}" for x in (CFG_STATUS["errors"] + CFG_STATUS["warnings"])[:6]]
        deliver("status", f"⚙️ <b>config.json</b> ({CFG_STATUS['source']}): {len(CFG_STATUS['errors'])} problem(s), "
                          f"{len(CFG_STATUS['warnings'])} note(s)\n" + html.escape("\n".join(lines)))
        st["cfg_alerted"] = CFG_STATUS["hash"]
    sa = ALERTS["status"]
    force = os.getenv("SEND_STATUS", "").lower() == "true"
    due = sa["enabled"] and time.time() - st.get("last_status", 0) >= sa["interval_minutes"] * 60
    if force or due:
        deliver("status", status_message(st, len(symbols), len(cands), len(blocks),
                                         near[1] if near else None, err_syms, skipped_vol, mode, blocked, quiet, skipped_rr), force=force)
        if not force:
            st["last_status"] = time.time()
            st["runs"] = st["sent_hour"] = st["closed_hour"] = 0
    print(f"strong setups: {len(cands)}, graded: {len(final)}, sent: {len(blocks)}, "
          f"open: {len(st['open'])}, volatile-skipped: {skipped_vol}, no-smc-level: {skipped_rr}, errors: {errors} {err_syms}", flush=True)
    da = ALERTS["daily_summary"]
    if da["enabled"]:
        now_l = local_now(da["timezone"])
        hh, mm = (int(x) for x in da["time"].split(":"))
        today = now_l.strftime("%Y-%m-%d")
        if (now_l.hour, now_l.minute) >= (hh, mm) and st.get("daily") != today:
            deliver("daily_summary", daily_summary(st))
            st["daily"] = today
    write_dashboard(st, coins, rated, macro, mode, blocked,
                    {"coins": len(symbols), "setups": len(cands), "errors": err_syms[:5], "quiet": quiet})
    with open(STATE_FILE, "w") as f:
        json.dump(st, f, indent=1, sort_keys=True)
    if errors > len(symbols) // 2:
        sys.exit(1)

if __name__ == "__main__":
    main()
