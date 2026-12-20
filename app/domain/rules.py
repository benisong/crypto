"""Pure default rules/config helpers for domain layer (no infrastructure imports)."""
from typing import Any, Dict, Optional

DEFAULT_PLAN_RULES_4H: Dict[str, float] = {
    "min_adx": 25.0,
    "min_sl_dist_pct": 2.0,
    "max_sl_dist_pct": 4.0,
    "min_rr": 1.5,
    "max_loss_pct": 5.0,
    "default_margin_pct": 3.0,
    "min_margin_pct": 1.0,
    "stale_minutes": 150.0,
}

DEFAULT_PLAN_RULES_1H: Dict[str, float] = {
    "min_adx": 20.0,
    "min_sl_dist_pct": 1.0,
    "max_sl_dist_pct": 2.5,
    "min_rr": 1.5,
    "max_loss_pct": 5.0,
    "default_margin_pct": 3.0,
    "min_margin_pct": 1.0,
    "stale_minutes": 90.0,
}

DEFAULT_DERIVATIVES_CONFIG: Dict[str, Any] = {
    "enable_derivatives": True,
    "derivatives_veto_enabled": False,
    "funding_rate_high_pct": 0.05,
    "funding_rate_low_pct": -0.05,
    "oi_change_high_pct": 3.0,
    "crowding_enabled": True,
    "divergence_enabled": True,
    "basis_extreme_pct": 0.5,
    "price_change_high_pct": 3.0,
    "oi_change_24h_high_pct": 10.0,
    "volume_ratio_high": 5.0,
}


def merge_plan_rules(mode: str, overrides: Optional[Dict[str, Any]]) -> Dict[str, float]:
    defaults = DEFAULT_PLAN_RULES_1H if mode == "1h" else DEFAULT_PLAN_RULES_4H
    result = dict(defaults)
    for key, value in (overrides or {}).items():
        if key in result:
            try:
                result[key] = float(value)
            except (TypeError, ValueError):
                pass
    return result


def merge_derivatives_config(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    result = dict(DEFAULT_DERIVATIVES_CONFIG)
    for key in result:
        if cfg and cfg.get(key) is not None:
            result[key] = cfg[key]
    return result
