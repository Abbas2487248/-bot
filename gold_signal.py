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
    """Return a BUY signal only when multiple price-action filters agree."""
    c15 = _candles("15m", "5d")
    c1h = _candles("1h", "3mo")
    price = c15[-1]["c"]

    # Higher-timeframe trend filter.
    closes1h = [c["c"] for c in c1h]
    trend_ok = closes1h[-1] > _ema(closes1h[-20:])

    # Bullish liquidity sweep: take a recent low and close back above it.
    prior_low = min(c["l"] for c in c15[-11:-1])
    sweep = c15[-1]["l"] < prior_low and c15[-1]["c"] > prior_low

    # Find the latest bearish candle followed by a bullish displacement candle.
    bull_zone = None
    for i in range(max(1, len(c15) - 30), len(c15) - 1):
        prev, nxt = c15[i - 1], c15[i]
        if prev["c"] < prev["o"] and nxt["c"] > nxt["o"] and nxt["c"] > prev["h"]:
            bull_zone = (prev["l"], prev["h"])
    near_bull_ob = bool(
        bull_zone and bull_zone[0] * 0.998 <= price <= bull_zone[1] * 1.006
    )
    bullish_close = c15[-1]["c"] > c15[-1]["o"]

    score = sum((trend_ok, sweep, near_bull_ob, bullish_close))
    if score < 3 or not trend_ok or not bullish_close:
        return None

    recent_low = min(c["l"] for c in c15[-10:])
    stop = min(recent_low, bull_zone[0] if bull_zone else recent_low)
    if stop >= price:
        return None
    risk = price - stop
    target = price + risk * 1.8
    confidence = 70 + score * 5
    return {
        "symbol": "XAUUSD",
        "action": "BUY",
        "price": price,
        "entry": price,
        "stop_loss": stop,
        "take_profit": target,
        "rr": 1.8,
        "confidence": min(confidence, 90),
        "reason": "اتجاه الساعة صاعد + تأكيد شمعة 15m" +
                  (" + سحب سيولة" if sweep else "") +
                  (" + منطقة طلب" if near_bull_ob else ""),
    }
