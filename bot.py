import http.client
import json
import os
from pathlib import Path
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from copy_engine import SmartMoneyCopyEngine, run_copy_engine_cycle
from gold_signal import scan_xau_buy_signal

try:
    from smart_sources import build_snapshots_from_smart_sources
except ImportError:
    from smart_sources import collect_smart_money_snapshots as build_snapshots_from_smart_sources

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("CHAT_ID", "745231179").strip()
GEMINI_KEY = os.getenv("GEMINI_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "PAXGUSDT", "EVAAUSDT"]

MIN_RR = float(os.getenv("MIN_RR", "1.4"))
MAX_DIFF_PCT = float(os.getenv("MAX_DIFF_PCT", "4.5"))
MIN_CONF = float(os.getenv("MIN_CONF", "60"))
COOLDOWN = int(os.getenv("COOLDOWN", "3600"))
INTERVAL = int(os.getenv("INTERVAL", "600"))
RUN_ONCE = os.getenv("RUN_ONCE", "0").strip() in {"1", "true", "yes"}
SEND_START_MSG = os.getenv("SEND_START_MSG", "1").strip() in {"1", "true", "yes"}

TZ_OFFSET_HOURS = int(os.getenv("TZ_OFFSET_HOURS", "3"))

PORTFOLIO_HOLDINGS: Dict[str, float] = {
    "BTCUSDT": 0.01,
    "ETHUSDT": 0.2,
    "SOLUSDT": 2.0,
    "PAXGUSDT": 0.1,
    "EVAAUSDT": 100.0,
}
PORTFOLIO_REPORT_EVERY = int(os.getenv("PORTFOLIO_REPORT_EVERY", "1"))

FEE_RT_PCT = float(os.getenv("FEE_RT_PCT", "0.19"))
MAX_EST_SLIPPAGE_PCT = float(os.getenv("MAX_EST_SLIPPAGE_PCT", "0.25"))
MIN_TP1_FEE_MULT = float(os.getenv("MIN_TP1_FEE_MULT", "3.0"))
MAX_OPEN_RISK_PCT = float(os.getenv("MAX_OPEN_RISK_PCT", "2.0"))
SESSION_LOSS_CAP_PCT = float(os.getenv("SESSION_LOSS_CAP_PCT", "5.0"))
MAX_CONSECUTIVE_LOSSES = int(os.getenv("MAX_CONSECUTIVE_LOSSES", "3"))
SHOCK_MOVE_PCT = float(os.getenv("SHOCK_MOVE_PCT", "3.0"))
PERPS_CASH_REF = float(os.getenv("PERPS_CASH_REF", "1000.0"))
CORRELATED_SYMBOLS = {"BTCUSDT", "ETHUSDT", "SOLUSDT"}

last_alert: Dict[str, float] = {}
cycle_count: int = 0
last_prices: Dict[str, float] = {}
consecutive_losses: int = 0
session_realized_pnl: float = 0.0
active_sim_positions: List[Dict[str, Any]] = []
slow_steps_streak: int = 0

BASE_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
}

KRAKEN_MAP = {
    "BTCUSDT": "XBTUSD",
    "ETHUSDT": "ETHUSD",
    "SOLUSDT": "SOLUSD",
}

GATE_MAP = {
    "BTCUSDT": "BTC_USDT",
    "ETHUSDT": "ETH_USDT",
    "SOLUSDT": "SOL_USDT",
    "PAXGUSDT": "PAXG_USDT",
    "EVAAUSDT": "EVAA_USDT",
}

CG_MAP = {
    "BTCUSDT": "bitcoin",
    "ETHUSDT": "ethereum",
    "SOLUSDT": "solana",
    "PAXGUSDT": "pax-gold",
    "EVAAUSDT": "evaa-protocol",
}

_copy_engine = SmartMoneyCopyEngine(
    wallets_file=str(Path("smart_wallets.json")),
    volume_spike_threshold=float(os.getenv("COPY_VOL_SPIKE_RATIO", "2.0")),
    trailing_trail_pct=float(os.getenv("COPY_TRAILING_PCT", "0.05")),
)


def format_time_12h(dt_utc: Optional[datetime] = None) -> str:
    if dt_utc is None:
        dt_utc = datetime.now(timezone.utc)
    local_dt = dt_utc + timedelta(hours=TZ_OFFSET_HOURS)
    hour_24 = local_dt.hour
    minute = local_dt.minute
    period = "ص" if hour_24 < 12 else "م"
    hour_12 = hour_24 % 12
    if hour_12 == 0:
        hour_12 = 12
    return f"{hour_12:02d}:{minute:02d} {period}"


def _fmt_12h_now() -> str:
    return format_time_12h()


def _fmt_px(val: Any) -> str:
    try:
        num = float(val)
        if num != num or num in (float("inf"), float("-inf")):
            return str(val)
        decimals = 4 if abs(num) < 10 else 2
        return f"{round(num, decimals):.{decimals}f}"
    except Exception:
        return str(val)


def record_step_health(elapsed_ms: float) -> None:
    global slow_steps_streak
    if elapsed_ms > 15000.0:
        slow_steps_streak += 1
        if slow_steps_streak >= 3:
            slow_steps_streak = 0
            print("⚠️ صحة التنفيذ: 3 خطوات بطيئة متتالية")
    else:
        slow_steps_streak = 0


def http_get_json(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: float = 15.0,
    retries: int = 2,
) -> Tuple[Optional[Any], Optional[str]]:
    last_err: Optional[str] = None
    for attempt in range(max(1, retries)):
        t0 = time.time()
        try:
            r = requests.get(url, params=params, headers=BASE_HEADERS, timeout=timeout)
            record_step_health((time.time() - t0) * 1000.0)
            if r.status_code == 200:
                return r.json(), None
            last_err = f"HTTP {r.status_code}: {r.text[:160]}"
        except Exception as e:
            record_step_health((time.time() - t0) * 1000.0)
            last_err = repr(e)
        if attempt < retries - 1:
            time.sleep(1.5 + attempt)
    return None, last_err


def http_post_json(
    url: str,
    payload: Dict[str, Any],
    timeout: float = 20.0,
    retries: int = 2,
) -> Any:
    last_err: Optional[str] = None
    headers = {**BASE_HEADERS, "Content-Type": "application/json; charset=utf-8"}
    for attempt in range(max(1, retries)):
        t0 = time.time()
        try:
            r = requests.post(url, json=payload, headers=headers, timeout=timeout)
            record_step_health((time.time() - t0) * 1000.0)
            if r.status_code == 200:
                return r.json()
            last_err = f"HTTP {r.status_code}: {r.text[:160]}"
        except Exception as e:
            record_step_health((time.time() - t0) * 1000.0)
            last_err = repr(e)
        if attempt < retries - 1:
            time.sleep(2.0 + attempt)
    raise RuntimeError(last_err or "فشل طلب POST")


def _parse_binance(data: Any) -> List[Dict[str, float]]:
    if not isinstance(data, list) or len(data) < 2:
        return []
    rows = data[-24:]
    candles: List[Dict[str, float]] = []
    for x in rows:
        if isinstance(x, list) and len(x) >= 6:
            candles.append(
                {
                    "o": float(x[1]),
                    "h": float(x[2]),
                    "l": float(x[3]),
                    "c": float(x[4]),
                    "v": float(x[5]),
                }
            )
    return candles


def _parse_kraken(data: Any) -> List[Dict[str, float]]:
    if not isinstance(data, dict):
        return []
    res = data.get("result", {})
    if not isinstance(res, dict):
        return []
    key = next((k for k in res if k != "last"), None)
    rows = res.get(key, [])[-24:] if key else []
    candles: List[Dict[str, float]] = []
    for x in rows:
        if isinstance(x, list) and len(x) >= 7:
            candles.append(
                {
                    "o": float(x[1]),
                    "h": float(x[2]),
                    "l": float(x[3]),
                    "c": float(x[4]),
                    "v": float(x[6]),
                }
            )
    return candles


def _parse_gate(data: Any) -> List[Dict[str, float]]:
    if not isinstance(data, list) or len(data) < 2:
        return []
    rows = list(reversed(data))[-24:]
    candles: List[Dict[str, float]] = []
    for x in rows:
        if isinstance(x, list) and len(x) >= 6:
            candles.append(
                {
                    "o": float(x[5]),
                    "h": float(x[3]),
                    "l": float(x[4]),
                    "c": float(x[2]),
                    "v": float(x[1]),
                }
            )
    return candles


def _parse_cg(data: Any) -> List[Dict[str, float]]:
    if not isinstance(data, dict):
        return []
    prices = data.get("prices", [])
    if not isinstance(prices, list) or len(prices) < 2:
        return []
    rows = prices[-24:]
    candles: List[Dict[str, float]] = []
    for idx, x in enumerate(rows):
        if isinstance(x, list) and len(x) >= 2:
            c_val = float(x[1])
            o_val = float(rows[idx - 1][1]) if idx > 0 else c_val
            candles.append(
                {
                    "o": o_val,
                    "h": max(o_val, c_val),
                    "l": min(o_val, c_val),
                    "c": c_val,
                    "v": 0.0,
                }
            )
    return candles


def get_ohlcv_tf(sym: str, tf: str = "1h") -> Tuple[List[Dict[str, float]], str]:
    errs: List[str] = []
    bn_interval = "15m" if tf == "15m" else "1h"

    bn_data, bn_err = http_get_json(
        "https://api.binance.com/api/v3/klines",
        params={"symbol": sym, "interval": bn_interval, "limit": 30},
        timeout=12.0,
        retries=2,
    )
    bn_candles = _parse_binance(bn_data) if bn_data else []
    if len(bn_candles) >= 20:
        return bn_candles, "Binance"
    if bn_err:
        errs.append(f"Binance({tf}):{bn_err}")

    kr_interval = 15 if tf == "15m" else 60
    for _ in range(2):
        if sym in KRAKEN_MAP:
            data, err = http_get_json(
                "https://api.kraken.com/0/public/OHLC",
                params={"pair": KRAKEN_MAP[sym], "interval": kr_interval},
                timeout=12.0,
                retries=1,
            )
            candles = _parse_kraken(data) if data else []
            if len(candles) >= 20:
                return candles, "Kraken (Backup)"
            if err:
                errs.append(f"Kraken:{err}")

        if sym in GATE_MAP:
            data, err = http_get_json(
                "https://api.gateio.ws/api/v4/spot/candlesticks",
                params={"currency_pair": GATE_MAP[sym], "interval": bn_interval, "limit": 30},
                timeout=12.0,
                retries=1,
            )
            candles = _parse_gate(data) if data else []
            if len(candles) >= 20:
                return candles, "Gate.io (Backup)"
            if err:
                errs.append(f"Gate:{err}")

        if tf == "1h" and sym in CG_MAP:
            data, err = http_get_json(
                f"https://api.coingecko.com/api/v3/coins/{CG_MAP[sym]}/market_chart",
                params={"vs_currency": "usd", "days": "2"},
                timeout=12.0,
                retries=1,
            )
            candles = _parse_cg(data) if data else []
            if len(candles) >= 20:
                return candles, "CoinGecko (Backup)"
            if err:
                errs.append(f"CG:{err}")

        time.sleep(1.5)

    raise RuntimeError(" | ".join(errs) if errs else f"تعذر جلب بيانات {sym} ({tf})")


def detect_order_block(candles: List[Dict[str, float]], price: float) -> Dict[str, Any]:
    bull_ob: Optional[Tuple[float, float]] = None
    bear_ob: Optional[Tuple[float, float]] = None

    for i in range(2, len(candles) - 1):
        prev_c = candles[i - 1]
        curr_c = candles[i]
        if prev_c["c"] < prev_c["o"] and curr_c["c"] > curr_c["o"]:
            bull_ob = (min(prev_c["l"], curr_c["l"]), max(prev_c["h"], curr_c["h"]))
        if prev_c["c"] > prev_c["o"] and curr_c["c"] < curr_c["o"]:
            bear_ob = (min(prev_c["l"], curr_c["l"]), max(prev_c["h"], curr_c["h"]))

    near_bull_ob = False
    near_bear_ob = False
    if bull_ob:
        lo, hi = bull_ob
        near_bull_ob = (lo * 0.992) <= price <= (hi * 1.008)
    if bear_ob:
        lo, hi = bear_ob
        near_bear_ob = (lo * 0.992) <= price <= (hi * 1.012)

    return {
        "bull_ob": bull_ob,
        "bear_ob": bear_ob,
        "near_bull_ob": near_bull_ob,
        "near_bear_ob": near_bear_ob,
    }


def get_liquidity_and_whales(
    sym: str, c15: List[Dict[str, float]], c1h: List[Dict[str, float]]
) -> Dict[str, Any]:
    price = c15[-1]["c"]
    vols15 = [c.get("v", 0.0) for c in c15[:-1] if c.get("v", 0.0) > 0]
    avg_vol15 = (sum(vols15) / len(vols15)) if vols15 else 0.0
    curr_vol15 = c15[-1].get("v", 0.0)
    vol_ratio15 = (curr_vol15 / avg_vol15) if avg_vol15 > 0 else 1.0

    prev_low15 = min(c["l"] for c in c15[-11:-1])
    prev_high15 = max(c["h"] for c in c15[-11:-1])
    sweep_bull15 = c15[-1]["l"] < prev_low15 and price > prev_low15
    sweep_bear15 = c15[-1]["h"] > prev_high15 and price < prev_high15

    prev_low1h = min(c["l"] for c in c1h[-11:-1])
    prev_high1h = max(c["h"] for c in c1h[-11:-1])
    sweep_bull1h = c1h[-1]["l"] < prev_low1h and c1h[-1]["c"] > prev_low1h
    sweep_bear1h = c1h[-1]["h"] > prev_high1h and c1h[-1]["c"] < prev_high1h

    imbalance_ratio = 1.0
    whale_side = "محايد"
    book_data, _ = http_get_json(
        "https://api.binance.com/api/v3/depth",
        params={"symbol": sym, "limit": 50},
        timeout=10.0,
        retries=2,
    )
    if isinstance(book_data, dict):
        bids = book_data.get("bids", [])
        asks = book_data.get("asks", [])
        bid_notional = sum(float(p) * float(q) for p, q in bids if len(p) and len(q)) if bids else 0.0
        ask_notional = sum(float(p) * float(q) for p, q in asks if len(p) and len(q)) if asks else 0.0
        if ask_notional > 0:
            imbalance_ratio = bid_notional / ask_notional
            if imbalance_ratio >= 1.25:
                whale_side = "تجميع شراء (أقوى Bids)"
            elif imbalance_ratio <= 0.80:
                whale_side = "تصريف بيع (أقوى Asks)"

    sweep_bull = sweep_bull15 or sweep_bull1h
    sweep_bear = sweep_bear15 or sweep_bear1h
    whale_signal = (vol_ratio15 >= 1.35) or sweep_bull or sweep_bear or (whale_side != "محايد")

    return {
        "vol_ratio": vol_ratio15,
        "sweep_bull": sweep_bull,
        "sweep_bear": sweep_bear,
        "imbalance_ratio": imbalance_ratio,
        "whale_side": whale_side,
        "whale_signal": whale_signal,
    }


def propose(
    sym: str,
    c15: List[Dict[str, float]],
    c1h: List[Dict[str, float]],
    ob15: Dict[str, Any],
    ob1h: Dict[str, Any],
    liq_info: Dict[str, Any],
) -> Dict[str, Any]:
    price = c15[-1]["c"]
    recent15 = c15[-10:]
    recent1h = c1h[-10:]

    if GEMINI_KEY:
        prompt = (
            f"You are a disciplined multi-timeframe trading analyst for {sym}. "
            f"Current close: {price}. "
            f"1h OB: near_bull={ob1h['near_bull_ob']}, near_bear={ob1h['near_bear_ob']}. "
            f"15m OB: near_bull={ob15['near_bull_ob']}, near_bear={ob15['near_bear_ob']}. "
            f"Liquidity/whales: vol15_ratio={liq_info['vol_ratio']:.2f}, sweep_bull={liq_info['sweep_bull']}, "
            f"sweep_bear={liq_info['sweep_bear']}, whale_side={liq_info['whale_side']}. "
            f"Recent 15m: {json.dumps(recent15)}. Recent 1h: {json.dumps(recent1h)}. "
            f"Propose BUY only when 15m/1h OB and liquidity align. Never return SELL. "
            f'Return JSON only: {{"action":"BUY"|"SELL"|"NONE","entry":float,"stop_loss":float,"take_profit":float,"confidence":int,"reason":"..."}}'
        )
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_KEY}"
            res = http_post_json(
                url,
                {"contents": [{"parts": [{"text": prompt}]}]},
                timeout=16.0,
                retries=2,
            )
            txt = (
                res.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                .strip()
            )
            if txt.startswith("```"):
                txt = txt.strip("`").replace("json", "", 1).strip()
            data = json.loads(txt)
            if isinstance(data, dict) and str(data.get("action", "NONE")).upper() == "BUY":
                return data
            return {"action": "NONE", "confidence": 0, "reason": "إشارات البيع معطلة؛ البوت شراء فقط"}
        except Exception:
            pass

    rng = max(sum((c["h"] - c["l"]) for c in c15[-6:]) / 6.0, price * 0.003)
    bull_ok = ob15["near_bull_ob"] or ob1h["near_bull_ob"]
    bear_ok = ob15["near_bear_ob"] or ob1h["near_bear_ob"]

    if bull_ok and (liq_info["sweep_bull"] or liq_info["imbalance_ratio"] >= 1.25):
        tf_txt = "1h + 15m" if (ob1h["near_bull_ob"] and ob15["near_bull_ob"]) else ("1h" if ob1h["near_bull_ob"] else "15m")
        return {
            "action": "BUY",
            "entry": price,
            "stop_loss": price - rng,
            "take_profit": price + rng * 1.6,
            "confidence": 68,
            "tf_used": tf_txt,
            "reason": f"بدعم سيولة شراء ({tf_txt})",
        }
    return {"action": "NONE", "confidence": 40, "reason": "NONE"}


def check_hardening_layers(
    sym: str,
    act: str,
    entry: float,
    sl: float,
    tp: float,
    price: float,
    c15: List[Dict[str, float]],
    c1h: List[Dict[str, float]],
) -> Tuple[bool, str, float]:
    c1h_close = c1h[-1]["c"]
    if c1h_close > 0:
        tf_gap_pct = abs(price - c1h_close) / c1h_close * 100.0
        if tf_gap_pct > 8.0:
            return False, f"TF Price Gap {tf_gap_pct:.1f}%", 1.0

    est_slippage_pct = max(0.02, min(0.25, abs(entry - price) / max(price, 1e-9) * 100.0))
    if est_slippage_pct > MAX_EST_SLIPPAGE_PCT:
        return False, f"Est Slippage {est_slippage_pct:.2f}%", 1.0

    tp1_move_pct = abs(tp - entry) / max(entry, 1e-9) * 100.0
    if tp1_move_pct < (FEE_RT_PCT * MIN_TP1_FEE_MULT):
        return False, "Target under 3x fees", 1.0

    if consecutive_losses >= MAX_CONSECUTIVE_LOSSES:
        return False, "Streak Stop", 1.0

    session_loss_cap_usd = PERPS_CASH_REF * (SESSION_LOSS_CAP_PCT / 100.0)
    if abs(min(0.0, session_realized_pnl)) >= session_loss_cap_usd:
        return False, "Session Stop", 1.0

    if sym in CORRELATED_SYMBOLS:
        for pos in active_sim_positions:
            if pos.get("symbol") in CORRELATED_SYMBOLS and pos.get("action") == act:
                return False, "Same Direction Correlation", 1.0

    risk_mult = 1.0
    last15 = c15[-1]
    candle_span_pct = ((last15["h"] - last15["l"]) / max(last15["l"], 1e-9)) * 100.0
    if candle_span_pct >= SHOCK_MOVE_PCT:
        risk_mult = 0.5

    return True, "OK", risk_mult


def check_harness(
    sym: str,
    prop: Dict[str, Any],
    price: float,
    c15: List[Dict[str, float]],
    c1h: List[Dict[str, float]],
    ob15: Dict[str, Any],
    ob1h: Dict[str, Any],
    liq_info: Dict[str, Any],
) -> Tuple[bool, str, float, float]:
    act = str(prop.get("action", "NONE")).upper()
    if act != "BUY":
        return False, "NONE", 0.0, 1.0
    if time.time() - last_alert.get(sym, 0.0) < COOLDOWN:
        return False, "Cooldown", 0.0, 1.0

    has_bull_ob = ob15["near_bull_ob"] or ob1h["near_bull_ob"]
    has_bear_ob = ob15["near_bear_ob"] or ob1h["near_bear_ob"]
    if act == "BUY" and not has_bull_ob:
        return False, "No Bullish OB (15m/1h)", 0.0, 1.0
    if act == "SELL" and not has_bear_ob:
        return False, "No Bearish OB (15m/1h)", 0.0, 1.0
    if not liq_info["whale_signal"]:
        return False, "No Whale/Liq", 0.0, 1.0

    try:
        conf = float(prop.get("confidence", 0.0))
        entry = float(prop["entry"])
        sl = float(prop["stop_loss"])
        tp = float(prop["take_profit"])
    except Exception:
        return False, "Invalid fields", 0.0, 1.0

    if conf < MIN_CONF:
        return False, f"Conf {conf:.0f}%", 0.0, 1.0
    if min(entry, sl, tp) <= 0 or price <= 0:
        return False, "Invalid price", 0.0, 1.0

    risk = (entry - sl) if act == "BUY" else (sl - entry)
    reward = (tp - entry) if act == "BUY" else (entry - tp)
    if risk <= 0 or reward <= 0:
        return False, "Bad direction", 0.0, 1.0

    rr = reward / risk
    if rr < MIN_RR:
        return False, f"R:R {rr:.2f}", rr, 1.0

    diff = abs(entry - price) / price * 100.0
    if diff > MAX_DIFF_PCT:
        return False, f"Diff {diff:.2f}%", rr, 1.0

    hard_ok, hard_reason, risk_mult = check_hardening_layers(
        sym, act, entry, sl, tp, price, c15, c1h
    )
    if not hard_ok:
        return False, hard_reason, rr, risk_mult

    return True, "OK", rr, risk_mult


def send_tg(text: str, retries: int = 4) -> Dict[str, Any]:
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("BOT_TOKEN أو CHAT_ID غير مضبوط")
    last_err: Optional[str] = None
    body_bytes = json.dumps({"chat_id": str(CHAT_ID), "text": text}, ensure_ascii=False).encode("utf-8")
    path = f"/bot{BOT_TOKEN}/sendMessage"
    headers = {
        "Host": "api.telegram.org",
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(body_bytes)),
        "Connection": "close",
    }
    for attempt in range(max(1, retries)):
        conn: Optional[http.client.HTTPSConnection] = None
        try:
            conn = http.client.HTTPSConnection("api.telegram.org", timeout=15.0)
            conn.request("POST", path, body=body_bytes, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            if resp.status == 200:
                parsed = json.loads(raw)
                if parsed.get("ok"):
                    return parsed
                last_err = f"Telegram rejected: {raw[:160]}"
            else:
                last_err = f"HTTP {resp.status}: {raw[:160]}"
        except Exception as e:
            last_err = repr(e)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        if attempt < retries - 1:
            time.sleep(2.0 + attempt)
    raise RuntimeError(last_err or "فشل إرسال رسالة تليجرام")


def get_portfolio_snapshot(prices_map: Dict[str, float]) -> Dict[str, Any]:
    total_val = 0.0
    breakdown_lines: List[str] = []
    for sym, qty in PORTFOLIO_HOLDINGS.items():
        px = prices_map.get(sym) or last_prices.get(sym)
        if px and qty > 0:
            val = float(px) * float(qty)
            total_val += val
            breakdown_lines.append(f"• {sym}: {_fmt_px(qty)} (${val:.2f})")
        elif qty > 0:
            breakdown_lines.append(f"• {sym}: {_fmt_px(qty)} (السعر غير متاح)")
    return {
        "total_val": total_val,
        "breakdown": "\n".join(breakdown_lines),
    }


def compute_breakeven_price(action: str, entry: float, fee_rt_pct: float = FEE_RT_PCT) -> float:
    factor = fee_rt_pct / 100.0
    if str(action).upper() == "BUY":
        return entry * (1.0 + factor)
    return entry * (1.0 - factor)


def run_smart_copy_hook(send_tg_func: Any) -> None:
    stamp = _fmt_12h_now()
    if os.getenv("STOP_ALL_TRADING", "0").strip() in {"1", "true", "yes"} or _copy_engine.stopped_manual:
        res = _copy_engine.stop_everything_now("مفتاح الإيقاف الطارئ مفعل")
        msg = (
            f"🛑 إيقاف شامل لمحرك النسخ ({stamp})\n"
            f"• الحالة: متوقف بالكامل\n"
            f"• السبب: {res['reason']}\n"
            f"• الصفقات المتأثرة: {res['affected_positions']}"
        )
        send_tg_func(msg)
        return

    snapshots_data = build_snapshots_from_smart_sources()
    snapshots = snapshots_data.get("snapshots", []) if isinstance(snapshots_data, dict) else []
    for snap in snapshots:
        status_text = _copy_engine.process_snapshot(snap)
        if status_text and any(tag in status_text for tag in ["🟢", "🔴"]):
            send_tg_func(f"🤖 محرك النسخ ({stamp})\n{status_text}")


def build_smart_money_report(wallets_file: str = "smart_wallets.json") -> str:
    cycle_result = run_copy_engine_cycle(wallets_file=str(Path(wallets_file)))
    summary_text = str(cycle_result.get("summary_text", ""))
    print(summary_text)
    return summary_text


def run_cycle() -> None:
    global cycle_count
    cycle_count += 1
    t_label = format_time_12h()
    print(f"\n--- {t_label} | دورة #{cycle_count} ---")
    cycle_prices: Dict[str, float] = {}

    for sym in SYMBOLS:
        try:
            c15, src15 = get_ohlcv_tf(sym, "15m")
            c1h, src1h = get_ohlcv_tf(sym, "1h")
            price = float(c15[-1]["c"])
            cycle_prices[sym] = price
            last_prices[sym] = price

            ob15 = detect_order_block(c15, price)
            ob1h = detect_order_block(c1h, price)
            liq_info = get_liquidity_and_whales(sym, c15, c1h)
            prop = propose(sym, c15, c1h, ob15, ob1h, liq_info)

            ok, reason, rr, risk_mult = check_harness(
                sym, prop, price, c15, c1h, ob15, ob1h, liq_info
            )
            src_label = src15 if src15 == src1h else f"{src15}/{src1h}"
            if not ok:
                print(f"[{sym}] ({src_label}): مرفوض {reason}")
            else:
                if prop.get("action") == "BUY":
                    ob_txt = f"1h:{ob1h['bull_ob']} | 15m:{ob15['bull_ob']}"
                else:
                    ob_txt = f"1h:{ob1h['bear_ob']} | 15m:{ob15['bear_ob']}"

                entry_px = float(prop["entry"])
                sl_px = float(prop["stop_loss"])
                tp2_px = float(prop["take_profit"])
                tp1_px = entry_px + (entry_px - sl_px)
                be_px = compute_breakeven_price(str(prop["action"]), entry_px)
                t_used = prop.get("tf_used", "15m+1h")
                msg = (
                    f"🟢 إشارة شراء BUY ({sym}) - {t_used}\n"
                    f"• الدخول: {_fmt_px(entry_px)}\n"
                    f"• وقف الخسارة SL: {_fmt_px(sl_px)}\n"
                    f"• الهدف الأول TP1 (1R): {_fmt_px(tp1_px)}\n"
                    f"• الهدف الثاني TP2: {_fmt_px(tp2_px)}\n"
                    f"• وقف التعادل بعد TP1 (+رسوم): {_fmt_px(be_px)}\n"
                    f"• الثقة: {_fmt_px(prop.get('confidence', 0))}% | R:R إلى TP2: {rr:.2f}\n"
                    f"• السعر الحالي: {_fmt_px(price)}\n"
                    f"• منطقة OB: {ob_txt}\n"
                    f"• السيولة/الحيتان: {liq_info['whale_side']} (Vol {liq_info['vol_ratio']:.2f}x)\n"
                    f"• المصدر: {src_label}\n"
                    f"• السبب: {prop.get('reason', '')}\n"
                    f"⚠️ إشارة تحليلية فقط؛ تحقق من السعر قبل أي تنفيذ."
                )
                send_tg(msg)
                last_alert[sym] = time.time()
                active_sim_positions.append({"symbol": sym, "action": prop.get("action")})
                print(f"[{sym}] ({src_label}): معتمد ✅ وأرسل إلى تليجرام")
        except Exception as e:
            print(f"❌ {sym}: {str(e)[:200]}")
        time.sleep(4)

    # XAU/USD spot gold: buy-only alerts, independent from crypto symbols.
    try:
        gold = scan_xau_buy_signal()
        if gold:
            gold_entry = float(gold["entry"])
            gold_sl = float(gold["stop_loss"])
            gold_tp2 = float(gold["take_profit"])
            gold_tp1 = gold_entry + (gold_entry - gold_sl)
            gold_msg = (
                f"🟢 إشارة شراء الذهب BUY (XAU/USD)\n"
                f"• الدخول: {_fmt_px(gold_entry)}\n"
                f"• وقف الخسارة SL: {_fmt_px(gold_sl)}\n"
                f"• الهدف الأول TP1 (1R): {_fmt_px(gold_tp1)}\n"
                f"• الهدف الثاني TP2: {_fmt_px(gold_tp2)}\n"
                f"• R:R إلى TP2: {gold['rr']:.2f} | الثقة: {gold['confidence']}%\n"
                f"• الفريمات: 15m + 1h\n"
                f"• السبب: {gold['reason']}\n"
                f"• المصدر: XAUS XAU/USD spot (سعر استرشادي، ليس سعر تنفيذ وسيط)\n"
                f"⚠️ إشارة تحليلية فقط؛ تحقق من السعر قبل أي تنفيذ."
            )
            send_tg(gold_msg)
            print("✅ تم إرسال إشارة شراء الذهب")
        else:
            print("[XAUUSD]: لا توجد فرصة شراء مستوفية للشروط")
    except Exception as e:
        print(f"⚠️ تعذر فحص الذهب XAU/USD: {str(e)[:180]}")

    if PORTFOLIO_REPORT_EVERY > 0 and (cycle_count % PORTFOLIO_REPORT_EVERY == 0):
        try:
            time.sleep(2)
            snap = get_portfolio_snapshot(cycle_prices)
            port_msg = (
                f"💼 تقرير المحفظة ({format_time_12h()})\n"
                f"• إجمالي القيمة التقديرية: ${snap['total_val']:.2f}\n"
                f"{snap['breakdown']}"
            )
            send_tg(port_msg)
            print("✅ تم إرسال تقرير المحفظة إلى تليجرام")
        except Exception as e:
            print(f"⚠️ تعذر إرسال تقرير المحفظة: {e}")

    try:
        run_smart_copy_hook(send_tg)
    except Exception as e:
        print(f"⚠️ تنبيه في hook المحافظ الذكية: {str(e)[:200]}")

    try:
        time.sleep(1)
        wallets_report = build_smart_money_report("smart_wallets.json")
        if wallets_report:
            send_tg(wallets_report)
            print("✅ تم إرسال ملخص المحافظ والنقاط الـ6 إلى تليجرام")
    except Exception as e:
        print(f"⚠️ تعذر إرسال ملخص المحافظ والنقاط الـ6: {str(e)[:200]}")


def main() -> None:
    print(f"🚀 {format_time_12h()} | أطر (15m + 1h) البوت يعمل الآن (Binance + OB وسيولة الحيتان)")
    if SEND_START_MSG:
        try:
            send_tg(
                f"✅ تم تشغيل البوت بنجاح ({format_time_12h()})\n"
                f"• الأطر الزمنية: 15m + 1h\n"
                f"• المصدر الأساسي: Binance\n"
                f"• الفلترة: Order Block + سيولة/حيتان + Hardening"
            )
            print("📩 رسالة اختبار البدء وصلت إلى تليجرام")
        except Exception as e:
            print(f"⚠️ فشل اختبار إرسال البدء: {e}")

    while True:
        run_cycle()
        if RUN_ONCE:
            break
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
