from dataclasses import dataclass, field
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
        return "غير متاح"
    return f"{round(num, decimals):.{decimals}f}"


def is_trading_stopped() -> bool:
    return _to_bool(os.getenv("STOP_ALL_TRADING", "0"))


def evaluate_buy_conditions(candidate: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(candidate, dict):
        return {
            "passed": False,
            "passed_count": 0,
            "total_conditions": 6,
            "reasons": ["بيانات العملة غير صالحة"],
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

    reasons: List[str] = []
    if not checks["dev_wallet_under_5pct"]:
        reasons.append(f"محفظة المطور ({_fmt_num(dev_wallet_pct)}%) ليست أقل من 5%")
    if not checks["top10_holders_under_35pct"]:
        reasons.append(f"أعلى 10 محافظ ({_fmt_num(top10_holders_pct)}%) ليست أقل من 35%")
    if not checks["no_bundled_buys"]:
        reasons.append("يوجد شراء مجمّع")
    if not checks["liquidity_locked"]:
        reasons.append("السيولة غير مقفلة")
    if not checks["price_change_1h_le_100pct"]:
        reasons.append(f"تغير السعر خلال ساعة ({_fmt_num(price_change_1h_pct)}%) أعلى من 100%")
    if not checks["smart_wallet_holding"]:
        reasons.append("المحفظة الذكية لا تحتفظ بالعملة حالياً")

    passed_count = sum(1 for v in checks.values() if v)
    return {
        "passed": all(checks.values()),
        "passed_count": passed_count,
        "total_conditions": 6,
        "reasons": reasons,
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
        reasons.append(f"تحقق وقف الخسارة ({_fmt_num(pnl_pct)}%)")
    if pnl_pct is not None and take_profit_pct is not None and pnl_pct >= abs(take_profit_pct):
        reasons.append(f"تحقق جني الأرباح ({_fmt_num(pnl_pct)}%)")

    return {
        "should_exit": len(reasons) > 0,
        "reasons": reasons,
    }


def _safe_collect_snapshots(wallets_file: str) -> Dict[str, Any]:
    path_obj = Path(wallets_file)
    target_path = str(path_obj)
    try:
        raw = collect_smart_money_snapshots(wallets_file=target_path)
    except TypeError:
        try:
            raw = collect_smart_money_snapshots()
        except Exception as exc:
            return {
                "total_wallets": 0,
                "evm_wallets_count": 0,
                "solana_wallets_count": 0,
                "other_wallets_count": 0,
                "items": [],
                "error": str(exc),
            }
    except Exception as exc:
        return {
            "total_wallets": 0,
            "evm_wallets_count": 0,
            "solana_wallets_count": 0,
            "other_wallets_count": 0,
            "items": [],
            "error": str(exc),
        }

    if isinstance(raw, dict):
        items = raw.get("items")
        if not isinstance(items, list):
            items = raw.get("snapshots") if isinstance(raw.get("snapshots"), list) else []

        evm_cnt = 0
        sol_cnt = 0
        other_cnt = 0
        for item in items:
            if isinstance(item, dict):
                ch = str(item.get("chain") or "evm").strip().lower()
                if ch == "solana" or ch == "sol":
                    sol_cnt += 1
                elif ch in {"evm", "ethereum", "eth", "polygon", "matic", "bsc", "bnb", "arbitrum", "base"}:
                    evm_cnt += 1
                else:
                    other_cnt += 1

        total_w = int(raw.get("total_wallets") or len(items))
        sol_total = int(raw.get("solana_wallets_count") or sol_cnt)
        evm_total = int(raw.get("evm_wallets_count") or evm_cnt)

        normalized = dict(raw)
        normalized["items"] = items
        normalized["total_wallets"] = total_w
        normalized["solana_wallets_count"] = sol_total
        normalized["evm_wallets_count"] = evm_total
        normalized["other_wallets_count"] = other_cnt
        return normalized

    if isinstance(raw, list):
        evm_cnt = 0
        sol_cnt = 0
        other_cnt = 0
        for item in raw:
            if isinstance(item, dict):
                ch = str(item.get("chain") or "evm").strip().lower()
                if ch == "solana" or ch == "sol":
                    sol_cnt += 1
                elif ch in {"evm", "ethereum", "eth", "polygon", "matic", "bsc", "bnb", "arbitrum", "base"}:
                    evm_cnt += 1
                else:
                    other_cnt += 1
        return {
            "total_wallets": len(raw),
            "evm_wallets_count": evm_cnt,
            "solana_wallets_count": sol_cnt,
            "other_wallets_count": other_cnt,
            "items": raw,
        }

    return {
        "total_wallets": 0,
        "evm_wallets_count": 0,
        "solana_wallets_count": 0,
        "other_wallets_count": 0,
        "items": [],
    }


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
        chain = str(data.get("chain") or "evm").strip().upper()
        token = data.get("token")
        has_new_buy = _to_bool(data.get("has_new_buy"))
        still_holding = _to_bool(data.get("still_holding"))

        if not wallet:
            return ""

        short_wallet = f"{wallet[:6]}...{wallet[-4:]}" if len(wallet) > 10 else wallet

        if is_trading_stopped() or self.stopped_manual:
            return f"🔴 [{chain}] محفظة {short_wallet}: متوقفة بسبب مفتاح الإيقاف"

        if has_new_buy and token:
            metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
            eval_res = evaluate_buy_conditions(metrics)
            if eval_res["passed"]:
                return (
                    f"🟢 [{chain}] محفظة {short_wallet} | عملة {token}: "
                    f"مستوفية للشروط ({eval_res['passed_count']}/6)"
                )
            reasons_txt = "، ".join(eval_res["reasons"])
            return (
                f"🟡 [{chain}] محفظة {short_wallet} | عملة {token}: "
                f"مستوفية ({eval_res['passed_count']}/6) — {reasons_txt}"
            )

        if still_holding and token:
            return f"🔵 [{chain}] محفظة {short_wallet} | عملة {token}: متابعة مستمرة"

        return ""

    def run_cycle(
        self,
        candidates: Optional[List[Dict[str, Any]]] = None,
        positions: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        stopped = is_trading_stopped() or self.stopped_manual
        snapshots_data = _safe_collect_snapshots(self.wallets_file)

        active_positions = list(positions) if positions is not None else self.positions
        active_candidates = list(candidates) if candidates is not None else self.candidates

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

        if stopped:
            for cand in active_candidates:
                rejected_entries.append(
                    {
                        "candidate": cand,
                        "passed_count": 0,
                        "total_conditions": 6,
                        "reasons": ["إيقاف التداول مفعل (STOP_ALL_TRADING)"],
                    }
                )
        else:
            for cand in active_candidates:
                result = evaluate_buy_conditions(cand)
                if result["passed"]:
                    approved_entries.append(
                        {
                            "candidate": cand,
                            "passed_count": result["passed_count"],
                            "total_conditions": result["total_conditions"],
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
                        }
                    )

        return {
            "trading_stopped": stopped,
            "snapshots": snapshots_data,
            "exits": exits,
            "approved_entries": approved_entries,
            "rejected_entries": rejected_entries,
            "open_positions_count": len(self.positions),
        }

    def format_summary(self, cycle_result: Dict[str, Any]) -> str:
        snaps = cycle_result.get("snapshots") if isinstance(cycle_result.get("snapshots"), dict) else {}
        total_w = int(snaps.get("total_wallets") or 0)
        evm_w = int(snaps.get("evm_wallets_count") or 0)
        sol_w = int(snaps.get("solana_wallets_count") or 0)
        stopped = bool(cycle_result.get("trading_stopped", False))

        approved_list = cycle_result.get("approved_entries") if isinstance(cycle_result.get("approved_entries"), list) else []
        rejected_list = cycle_result.get("rejected_entries") if isinstance(cycle_result.get("rejected_entries"), list) else []
        exits_list = cycle_result.get("exits") if isinstance(cycle_result.get("exits"), list) else []

        approved = len(approved_list)
        rejected = len(rejected_list)
        exits = len(exits_list)

        status_line = "⛔ التداول متوقف (STOP_ALL_TRADING)" if stopped else "✅ التداول نشط"
        lines = [
            status_line,
            f"المحافظ: {total_w} إجمالي | {evm_w} EVM | {sol_w} سولانا",
            f"تقرير الشروط الـ6: {approved} مقبول | {rejected} مرفوض | {exits} خروج",
        ]

        for entry in approved_list[:5]:
            cand = entry.get("candidate") if isinstance(entry.get("candidate"), dict) else {}
            sym = cand.get("symbol") or cand.get("token") or cand.get("address") or "عملة"
            lines.append(f"🟢 جاهز ({entry.get('passed_count', 6)}/6): {sym}")

        for entry in rejected_list[:5]:
            cand = entry.get("candidate") if isinstance(entry.get("candidate"), dict) else {}
            sym = cand.get("symbol") or cand.get("token") or cand.get("address") or "عملة"
            p_cnt = entry.get("passed_count", 0)
            reasons = entry.get("reasons") if isinstance(entry.get("reasons"), list) else []
            reason_txt = "، ".join(str(r) for r in reasons[:3]) if reasons else "غير مستوفٍ"
            lines.append(f"🟡 مرفوض ({p_cnt}/6) [{sym}]: {reason_txt}")

        return "\n".join(lines)


def run_copy_engine_cycle(wallets_file: str = "smart_wallets.json") -> Dict[str, Any]:
    engine = SmartMoneyCopyEngine(
        wallets_file=wallets_file,
        volume_spike_threshold=_to_float(os.getenv("COPY_VOL_SPIKE_RATIO")) or 2.0,
        trailing_trail_pct=_to_float(os.getenv("COPY_TRAILING_PCT")) or 0.05,
    )
    result = engine.run_cycle()
    result["summary_text"] = engine.format_summary(result)
    return result
