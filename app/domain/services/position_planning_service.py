"""Position planning service: normalize strategy mode signal for the planner."""
from typing import Any, Dict, Optional

from app.domain.rules import merge_plan_rules


def normalize_signal_for_planner(signal: Dict[str, Any], mode: str) -> Dict[str, Any]:
    if mode != "1h":
        return signal
    normalized = dict(signal)
    normalized["direction_4h"] = signal.get("direction") or {}
    normalized["timing_1h"] = signal.get("timing_1h") or {}
    return normalized


def build_signal_doc_for_mode(signal_doc: Dict[str, Any], mode: str) -> Dict[str, Any]:
    strategies = signal_doc.get("strategies") or {}
    mode_block = strategies.get(mode) or {}
    mode_signals = mode_block.get("signals")
    if mode_signals is None:
        mode_signals = signal_doc.get("signals") or {}
    normalized = {}
    for symbol, sig in mode_signals.items():
        if isinstance(sig, dict):
            normalized[symbol] = normalize_signal_for_planner(sig, mode)
    return {
        "version": signal_doc.get("version"),
        "generated_at": signal_doc.get("generated_at"),
        "signals": normalized,
    }


class PositionPlanningService:
    def __init__(self, rules_provider=None):
        self.rules_provider = rules_provider

    def _rules(self, mode: str) -> Dict[str, float]:
        if self.rules_provider is None:
            return merge_plan_rules(mode, {})
        return self.rules_provider(mode)

    def compute_plan(
        self,
        signal_doc: Dict[str, Any],
        live_prices: Dict[str, Optional[float]],
        balance: float,
        leverage: float,
        margin_pct: float,
        mode: str = "4h",
        signal_age_minutes: Optional[float] = 0,
        rules_override: Optional[Dict[str, float]] = None,
        created_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        from pipeline.position_planner import compute_plan

        rules = rules_override or self._rules(mode)
        mode_doc = build_signal_doc_for_mode(signal_doc, mode)
        plan = compute_plan(
            mode_doc,
            live_prices,
            balance,
            leverage,
            margin_pct,
            rules=rules,
            signal_age_minutes=signal_age_minutes,
        )
        plan["strategy_mode"] = mode
        if created_at is not None:
            plan["created_at"] = created_at
        return plan
