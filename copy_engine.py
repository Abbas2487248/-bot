from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from smart_sources import collect_smart_money_snapshots


@dataclass
class TokenSnapshot:
    wallet: str
    chain: str = "evm"
    token: Optional[str] = None
    still_holding: bool = False
    has_new_buy: bool = False
    note: str = ""
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        normalized_chain = str(self.chain or "evm").strip().lower()
        return {
            "wallet": str(self.wallet).strip(),
            "chain": normalized_chain,
            "token": self.token,
            "still_holding": bool(self.still_holding),
            "has_new_buy": bool(self.has_new_buy),
            "note": str(self.note or ""),
            "metrics": dict(self.metrics) if isinstance(self.metrics, dict) else {},
        }


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
        if num != num or num in (float("inf"), float("-inf")):
            return None
        return num
    except (TypeError, ValueError):
        return None


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {
            "1",
            "true",
            "yes",
            "y",
            "on",
            "locked",
            "ok",
            "passed",
        }
    return False


def _fmt_num(value: Any, decimals: int = 2) -> str:
    num = _to_float(value)
    if num is None:
        return "N/A"
    return f"{round(num, decimals):.{decimals}f}"


def _classify_chain(chain_value: Any, address_value: Any = "") -> str:
    ch = str(chain_value or "").strip().lower()
    addr = str(address_value or "").strip()
    if ch in {"solana", "sol"}:
        return "solana"
    if ch in {"evm", "ethereum", "eth", "polygon", "matic", "bsc", "bnb", "arbitrum", "base"}:
        return "evm"
    if addr.startswith("0x") and len(addr) >= 40:
        return "evm"
    return ch or "evm"


def is_trading_stopped() -> bool:
    return _to_bool(os.getenv("STOP_ALL_TRADING", "0"))


def _read_wallets_file_fallback(wallets_file: str) -> List[Dict[str, Any]]:
    path = Path(wallets_file)
    if not path.is_absolute():
        base_dir = Path(__file__).resolve().parent
        candidate_path = base_dir / path
        if candidate_path.exists():
            path = candidate_path
    if not path.exists():
        return []
    try:
        content = path.read_text(encoding="utf-8")
        data = json.loads(content)
        if isinstance(data, list):
            return [w for w in data if isinstance(w, dict)]
        if isinstance(data, dict):
            wallets = data.get("wallets")
            if isinstance(wallets, list):
                return [w for w in wallets if isinstance(w, dict)]
    except Exception:
        return []
    return []


def evaluate_buy_conditions(candidate: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(candidate, dict):
        return {
            "passed": False,
            "passed_count": 0,
            "total_conditions": 6,
            "reasons": ["بيانات العملة غير صالحة"],
            "details": [
                "1. محفظة المطور (<5%): ❌",
                "2. أعلى 10 محافظ (<35%): ❌",
                "3. بدون شراء مجمّع: ❌",
                "4. السيولة مقفلة: ❌",
                "5. تغير السعر 1h (<=100%): ❌",
                "6. احتفاظ المحفظة الذكية: ❌",
            ],
            "checks": {},
        }

    dev_wallet_pct = _to_float(candidate.get("dev_wallet_pct"))
    top10_holders_pct = _to_float(candidate.get("top10_holders_pct"))
    no_bundled_buys = _to_bool(candidate.get("no_bundled_buys"))
    liquidity_locked = _to_bool(candidate.get("liquidity_locked"))
    price_change_1h_pct = _to_float(candidate.get("price_change_1h_pct"))
    smart_wallet_holding = _to_bool(candidate.get("smart_wallet_holding"))

    checks = {
        "dev_wallet_under_5pct": dev_wallet_pct is not None and dev_wallet_pct < 5.0,
        "top10_holders_under_35pct": top10_holders_pct is not None and top10_holders_pct < 35.0,
        "no_bundled_buys": no_bundled_buys,
        "liquidity_locked": liquidity_locked,
        "price_change_1h_le_100pct": price_change_1h_pct is not None and price_change_1h_pct <= 100.0,
        "smart_wallet_holding": smart_wallet_holding,
    }

    details = [
        f"1. محفظة المطور (<5%): {'✅' if checks['dev_wallet_under_5pct'] else '❌'} ({_fmt_num(dev_wallet_pct)}%)",
        f"2. أعلى 10 محافظ (<35%): {'✅' if checks['top10_holders_under_35pct'] else '❌'} ({_fmt_num(top10_holders_pct)}%)",
        f"3. بدون شراء مجمّع: {'✅' if checks['no_bundled_buys'] else '❌'}",
        f"4. السيولة مقفلة: {'✅' if checks['liquidity_locked'] else '❌'}",
        f"5. تغير السعر 1h (<=100%): {'✅' if checks['price_change_1h_le_100pct'] else '❌'} ({_fmt_num(price_change_1h_pct)}%)",
        f"6. احتفاظ المحفظة الذكية: {'✅' if checks['smart_wallet_holding'] else '❌'}",
    ]

    reasons: List[str] = []
    if not checks["dev_wallet_under_5pct"]:
        reasons.append(f"محفظة المطور ({_fmt_num(dev_wallet_pct)}%) >= 5%")
    if not checks["top10_holders_under_35pct"]:
        reasons.append(f"أعلى 10 محافظ ({_fmt_num(top10_holders_pct)}%) >= 35%")
    if not checks["no_bundled_buys"]:
        reasons.append("شراء مجمّع")
    if not checks["liquidity_locked"]:
        reasons.append("السيولة غير مقفلة")
    if not checks["price_change_1h_le_100pct"]:
        reasons.append(f"تغير السعر 1h ({_fmt_num(price_change_1h_pct)}%) > 100%")
    if not checks["smart_wallet_holding"]:
        reasons.append("المحفظة الذكية لا تحتفظ بالعملة")

    passed_count = sum(1 for v in checks.values() if v)
    return {
        "passed": all(checks.values()),
        "passed_count": passed_count,
        "total_conditions": 6,
        "reasons": reasons,
        "details": details,
        "checks": checks,
    }


def evaluate_exit_conditions(position: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(position, dict):
        return {"should_exit": False, "reasons": []}

    reasons: List[str] = []
    smart_wallet_exited = _to_bool(position.get("smart_wallet_exited"))
    pnl_pct = _to_float(position.get("pnl_pct"))
    stop_loss_pct = _to_float(position.get("stop_loss_pct"))
    take_profit_pct = _to_float(position.get("take_profit_pct"))

    if smart_wallet_exited:
        reasons.append("خروج المحفظة الذكية")
    if pnl_pct is not None and stop_loss_pct is not None and pnl_pct <= -abs(stop_loss_pct):
        reasons.append(f"وقف خسارة ({_fmt_num(pnl_pct)}%)")
    if pnl_pct is not None and take_profit_pct is not None and pnl_pct >= abs(take_profit_pct):
        reasons.append(f"جني أرباح ({_fmt_num(pnl_pct)}%)")

    return {
        "should_exit": len(reasons) > 0,
        "reasons": reasons,
    }


def _safe_collect_snapshots(wallets_file: str) -> Dict[str, Any]:
    path_obj = Path(wallets_file)
    if not path_obj.is_absolute():
        base_dir = Path(__file__).resolve().parent
        candidate_path = base_dir / path_obj
        if candidate_path.exists():
            path_obj = candidate_path

    target_path = str(path_obj)
    raw: Any = None
    error_msg: Optional[str] = None

    try:
        raw = collect_smart_money_snapshots(wallets_file=target_path)
    except TypeError:
        try:
            raw = collect_smart_money_snapshots()
        except Exception as exc:
            error_msg = str(exc)
    except Exception as exc:
        error_msg = str(exc)

    items: List[Dict[str, Any]] = []
    if isinstance(raw, dict):
        candidate_items = raw.get("items")
        if not isinstance(candidate_items, list):
            candidate_items = raw.get("snapshots") if isinstance(raw.get("snapshots"), list) else []
        items = [x for x in candidate_items if isinstance(x, dict)]
    elif isinstance(raw, list):
        items = [x for x in raw if isinstance(x, dict)]

    if not items:
        fallback_wallets = _read_wallets_file_fallback(target_path)
        for idx, w in enumerate(fallback_wallets, start=1):
            if w.get("enabled") is False:
                continue
            addr = str(w.get("address") or w.get("wallet") or "").strip()
            if not addr:
                continue
            label = str(w.get("label") or f"Wallet {idx}").strip()
            ch = _classify_chain(w.get("chain"), addr)
            items.append(
                {
                    "wallet": addr,
                    "label": label,
                    "chain": ch,
                    "token": w.get("token"),
                    "still_holding": _to_bool(w.get("still_holding")),
                    "has_new_buy": _to_bool(w.get("has_new_buy")),
                    "note": "محمّلة من smart_wallets.json",
                    "metrics": w.get("metrics") if isinstance(w.get("metrics"), dict) else {},
                }
            )

    evm_cnt = 0
    sol_cnt = 0
    other_cnt = 0
    for item in items:
        ch = _classify_chain(item.get("chain"), item.get("wallet"))
        item["chain"] = ch
        if ch == "solana":
            sol_cnt += 1
        elif ch == "evm":
            evm_cnt += 1
        else:
            other_cnt += 1

    total_w = len(items)
    result: Dict[str, Any] = {
        "total_wallets": total_w,
        "evm_wallets_count": evm_cnt,
        "solana_wallets_count": sol_cnt,
        "other_wallets_count": other_cnt,
        "items": items,
    }
    if error_msg:
        result["source_note"] = f"fallback ({error_msg})"
    return result


def _build_candidates_from_snapshots(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    built: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
        token = item.get("token")
        wallet = str(item.get("wallet") or "").strip()
        label = str(item.get("label") or "").strip()
        chain = str(item.get("chain") or "evm").strip().upper()

        has_metrics = bool(metrics)
        has_token = bool(token)
        if has_metrics or has_token:
            cand = dict(metrics)
            cand.setdefault("symbol", token or label or (wallet[:8] if wallet else "Asset"))
            cand.setdefault("token", token)
            cand.setdefault("wallet", wallet)
            cand.setdefault("chain", chain)
            if "smart_wallet_holding" not in cand:
                cand["smart_wallet_holding"] = _to_bool(item.get("still_holding")) or _to_bool(item.get("has_new_buy"))
            built.append(cand)
    return built


class SmartMoneyCopyEngine:
    def __init__(
        self,
        wallets_file: str = "smart_wallets.json",
        volume_spike_threshold: float = 2.0,
        trailing_trail_pct: float = 0.05,
        positions: Optional[List[Dict[str, Any]]] = None,
        candidates: Optional[List[Dict[str, Any]]] = None,
        **kwargs: Any,
    ) -> None:
        self.wallets_file = str(Path(wallets_file))
        self.volume_spike_threshold = float(volume_spike_threshold)
        self.trailing_trail_pct = float(trailing_trail_pct)
        self.positions: List[Dict[str, Any]] = list(positions) if positions else []
        self.candidates: List[Dict[str, Any]] = list(candidates) if candidates else []
        self.extra_config: Dict[str, Any] = dict(kwargs)
        self.stopped_manual: bool = False

    def stop_everything_now(self, reason: str = "إيقاف طارئ") -> Dict[str, Any]:
        self.stopped_manual = True
        affected = len(self.positions)
        self.positions = []
        return {
            "stopped": True,
            "reason": str(reason),
            "affected_positions": affected,
        }

    def process_snapshot(self, snap: Any) -> str:
        if isinstance(snap, TokenSnapshot):
            data = snap.to_dict()
        elif isinstance(snap, dict):
            data = snap
        else:
            return ""

        wallet = str(data.get("wallet") or "").strip()
        chain = _classify_chain(data.get("chain"), wallet).upper()
        token = data.get("token")
        has_new_buy = _to_bool(data.get("has_new_buy"))
        still_holding = _to_bool(data.get("still_holding"))

        if not wallet:
            return ""

        short_wallet = f"{wallet[:6]}...{wallet[-4:]}" if len(wallet) > 10 else wallet

        if is_trading_stopped() or self.stopped_manual:
            return f"🔴 [{chain}] محفظة {short_wallet}: متوقفة"

        if has_new_buy and token:
            metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
            eval_res = evaluate_buy_conditions(metrics)
            if eval_res["passed"]:
                return f"🟢 [{chain}] محفظة {short_wallet} | {token}: مستوفية ({eval_res['passed_count']}/6)"
            reasons_txt = "، ".join(eval_res["reasons"])
            return f"🟡 [{chain}] محفظة {short_wallet} | {token}: ({eval_res['passed_count']}/6) — {reasons_txt}"

        if still_holding and token:
            return f"🔵 [{chain}] محفظة {short_wallet} | {token}: متابعة"

        return f"⚪ [{chain}] محفظة {short_wallet}: بانتظار إشارة"

    def run_cycle(
        self,
        candidates: Optional[List[Dict[str, Any]]] = None,
        positions: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        stopped = is_trading_stopped() or self.stopped_manual
        snapshots_data = _safe_collect_snapshots(self.wallets_file)
        items = snapshots_data.get("items") if isinstance(snapshots_data.get("items"), list) else []

        active_positions = list(positions) if positions is not None else self.positions
        if candidates is not None:
            active_candidates = list(candidates)
        elif self.candidates:
            active_candidates = list(self.candidates)
        else:
            active_candidates = _build_candidates_from_snapshots(items)

        exits: List[Dict[str, Any]] = []
        kept_positions: List[Dict[str, Any]] = []
        for pos in active_positions:
            exit_eval = evaluate_exit_conditions(pos)
            if exit_eval["should_exit"]:
                exits.append({"position": pos, "reasons": exit_eval["reasons"]})
            else:
                kept_positions.append(pos)

        self.positions = kept_positions

        approved_entries: List[Dict[str, Any]] = []
        rejected_entries: List[Dict[str, Any]] = []

        for cand in active_candidates:
            result = evaluate_buy_conditions(cand)
            if stopped:
                entry_reasons = ["إيقاف التداول مفعل (STOP_ALL_TRADING)"] + list(result["reasons"])
                rejected_entries.append(
                    {
                        "candidate": cand,
                        "passed_count": result["passed_count"],
                        "total_conditions": result["total_conditions"],
                        "reasons": entry_reasons,
                        "details": result["details"],
                    }
                )
            elif result["passed"]:
                approved_entries.append(
                    {
                        "candidate": cand,
                        "passed_count": result["passed_count"],
                        "total_conditions": result["total_conditions"],
                        "details": result["details"],
                        "checks": result["checks"],
                    }
                )
            else:
                rejected_entries.append(
                    {
                        "candidate": cand,
                        "passed_count": result["passed_count"],
                        "total_conditions": result["total_conditions"],
                        "reasons": result["reasons"],
                        "details": result["details"],
                    }
                )

        cycle_output: Dict[str, Any] = {
            "trading_stopped": stopped,
            "snapshots": snapshots_data,
            "exits": exits,
            "approved_entries": approved_entries,
            "rejected_entries": rejected_entries,
            "open_positions_count": len(self.positions),
        }
        report_text = self.format_summary(cycle_output)
        cycle_output["summary_text"] = report_text
        cycle_output["telegram_report"] = report_text
        return cycle_output

    def format_summary(self, cycle_result: Dict[str, Any]) -> str:
        snaps = cycle_result.get("snapshots") if isinstance(cycle_result.get("snapshots"), dict) else {}
        total_w = int(snaps.get("total_wallets") or 0)
        evm_w = int(snaps.get("evm_wallets_count") or 0)
        sol_w = int(snaps.get("solana_wallets_count") or 0)
        other_w = int(snaps.get("other_wallets_count") or 0)
        items = snaps.get("items") if isinstance(snaps.get("items"), list) else []

        stopped = bool(cycle_result.get("trading_stopped", False))
        approved_list = cycle_result.get("approved_entries") if isinstance(cycle_result.get("approved_entries"), list) else []
        rejected_list = cycle_result.get("rejected_entries") if isinstance(cycle_result.get("rejected_entries"), list) else []
        exits_list = cycle_result.get("exits") if isinstance(cycle_result.get("exits"), list) else []

        status_line = "⛔ التداول متوقف (STOP_ALL_TRADING)" if stopped else "✅ التداول نشط"
        lines: List[str] = [
            "📊 ملخص المحافظ والنقاط الـ6",
            status_line,
            f"• المحافظ: {total_w} إجمالي | {evm_w} EVM | {sol_w} سولانا" + (f" | {other_w} أخرى" if other_w else ""),
            f"• النقاط الـ6: {len(approved_list)} مقبول | {len(rejected_list)} مرفوض | {len(exits_list)} خروج",
        ]

        if items:
            lines.append("• قائمة المحافظ:")
            for w_item in items[:8]:
                addr = str(w_item.get("wallet") or "").strip()
                short_addr = f"{addr[:6]}...{addr[-4:]}" if len(addr) > 10 else (addr or "غير معروف")
                lbl = str(w_item.get("label") or "").strip()
                ch = str(w_item.get("chain") or "evm").strip().upper()
                title = f"{lbl} ({short_addr})" if lbl else short_addr
                lines.append(f"  - [{ch}] {title}")
        else:
            lines.append("• قائمة المحافظ: لا توجد محافظ مفعّلة حالياً")

        if approved_list:
            lines.append("• المقبولون (6/6):")
            for entry in approved_list[:5]:
                cand = entry.get("candidate") if isinstance(entry.get("candidate"), dict) else {}
                sym = cand.get("symbol") or cand.get("token") or cand.get("wallet") or "عملة"
                lines.append(f"  🟢 {sym} ({entry.get('passed_count', 6)}/6)")

        if rejected_list:
            lines.append("• فحص النقاط الـ6 للمرشحين:")
            for entry in rejected_list[:5]:
                cand = entry.get("candidate") if isinstance(entry.get("candidate"), dict) else {}
                sym = cand.get("symbol") or cand.get("token") or cand.get("wallet") or "عملة"
                p_cnt = entry.get("passed_count", 0)
                reasons = entry.get("reasons") if isinstance(entry.get("reasons"), list) else []
                r_txt = "، ".join(str(r) for r in reasons[:3]) if reasons else "لم تكتمل الشروط"
                lines.append(f"  🟡 {sym} ({p_cnt}/6): {r_txt}")
        elif not approved_list:
            lines.append("• فحص النقاط الـ6: لا توجد عملات مرشحة للفحص في هذه الدورة")

        return "\n".join(lines)


def run_copy_engine_cycle(wallets_file: str = "smart_wallets.json") -> Dict[str, Any]:
    engine = SmartMoneyCopyEngine(
        wallets_file=wallets_file,
        volume_spike_threshold=_to_float(os.getenv("COPY_VOL_SPIKE_RATIO")) or 2.0,
        trailing_trail_pct=_to_float(os.getenv("COPY_TRAILING_PCT")) or 0.05,
    )
    result = engine.run_cycle()
    report_text = engine.format_summary(result)
    result["summary_text"] = report_text
    result["telegram_report"] = report_text
    return result


def get_wallets_and_conditions_report(wallets_file: str = "smart_wallets.json") -> str:
    res = run_copy_engine_cycle(wallets_file=wallets_file)
    return str(res.get("telegram_report") or res.get("summary_text") or "")
