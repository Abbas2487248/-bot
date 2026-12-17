"""Conservative XAU/USD buy-only signal scanner using XAUS chart data."""
from datetime import datetime, timezone
import requests


BASE = "https://xaus.com/api/v1/chart"


def _candles(interval, range_):
    response = requests.get(
        BASE,
        params={"symbol": "xau", "range": range_, "interval": interval},
        timeout=20,
        headers={"User-Agent": "COCFARM-TradingBot/1.0"},
    )
    response.raise_for_status()
    data = response.json()
    state = data.get("data_state", {})
    if state.get("status") != "fresh":
        raise RuntimeError("بيانات الذهب ليست حديثة؛ تم إلغاء الفحص")
    updated = data.get("updated_at")
    if updated:
        stamp = datetime.fromisoformat(updated.replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        if age > 900 or age < -60:
            raise RuntimeError("توقيت بيانات الذهب قديم أو غير صالح")
    points = data.get("points", [])
    rows = []
    for p in points:
        try:
            row = {k: float(p[k]) for k in ("o", "h", "l", "c")}
            if min(row.values()) > 0 and row["h"] >= row["l"]:
                rows.append(row)
        except (KeyError, TypeError, ValueError):
            continue
    if len(rows) < 25:
        raise RuntimeError(f"شموع الذهب غير كافية للفريم {interval}")
    return rows[-100:]


def _ema(values, period=20):
    alpha = 2.0 / (period + 1.0)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def scan_xau_buy_signal():
    """Conservative XAU/USD BUY-only scanner with aligned 1h/15m trend and price action."""
    c15 = _candles("15m", "5d")
    c1h = _candles("1h", "3mo")
    price = c15[-1]["c"]

    closes1h = [c["c"] for c in c1h]
    closes15 = [c["c"] for c in c15]
    ema1h = _ema(closes1h[-20:], 20)
    ema1h_prev = _ema(closes1h[-21:-1], 20)
    ema15 = _ema(closes15[-20:], 20)
    ema15_prev = _ema(closes15[-21:-1], 20)
    trend1h = closes1h[-1] > ema1h and ema1h > ema1h_prev
    trend15 = closes15[-1] > ema15 and ema15 > ema15_prev

    # Bullish liquidity sweep: wick below recent lows followed by a close back above.
    prior_low = min(c["l"] for c in c15[-11:-1])
    sweep = c15[-1]["l"] < prior_low and price > prior_low and price > c15[-1]["o"]

    # Demand OB: bearish candle followed by strong bullish displacement breaking local highs.
    recent = c15[-40:]
    spans = [c["h"] - c["l"] for c in recent[-21:-1]]
    atr = sum(spans) / max(1, len(spans))
    bull_zone = None
    if atr > 0:
        for i in range(max(2, len(recent) - 20), len(recent) - 1):
            prev, nxt = recent[i - 1], recent[i]
            local_high = max(x["h"] for x in recent[max(0, i - 8):i])
            displacement = nxt["c"] > nxt["o"] and (nxt["c"] - nxt["o"]) >= atr * 0.8
            if prev["c"] < prev["o"] and displacement and nxt["c"] > local_high:
                candidate = (prev["l"], prev["h"])
                if not any(x["c"] < candidate[0] for x in recent[i + 2:]):
                    bull_zone = candidate

    near_bull_ob = bool(
        bull_zone and bull_zone[0] * 0.998 <= price <= bull_zone[1] * 1.004
    )
    bullish_close = c15[-1]["c"] > c15[-1]["o"]

    # Require both timeframe trends, a valid demand block, and bullish candle confirmation.
    if not (trend1h and trend15 and near_bull_ob and bullish_close and sweep):
        return None

    recent_low = min(c["l"] for c in c15[-10:])
    stop = min(recent_low, bull_zone[0])
    if stop >= price:
        return None
    risk = price - stop
    target = price + risk * 1.8
    return {
        "symbol": "XAUUSD",
        "action": "BUY",
        "price": price,
        "entry": price,
        "stop_loss": stop,
        "take_profit": target,
        "rr": 1.8,
        "confidence": 85,
        "reason": "اتجاه الساعة و15m صاعد + كسر هيكل صاعد وOB طلب صالح + سحب سيولة بيعي مع إغلاق تأكيدي",
    }
