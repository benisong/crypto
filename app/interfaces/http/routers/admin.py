"""v4 admin config router."""
import math
from typing import Any, Dict, Optional

from fastapi import APIRouter, Cookie, HTTPException
from pydantic import BaseModel

import auth
import storage
from app.config import (
    DEFAULT_PLAN_RULES_1H,
    DEFAULT_PLAN_RULES_4H,
    VALID_ENGINE_MODES,
    get_derivatives_config,
    get_plan_rules,
)

router = APIRouter()


class V4ConfigUpdate(BaseModel):
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    llm_model: Optional[str] = None
    enable_ai: Optional[bool] = None
    symbols: Optional[list[str]] = None
    atr_sl_multiplier: Optional[float] = None
    atr_tp_multiplier: Optional[float] = None
    max_funding_rate_pct: Optional[float] = None
    custom_rss_feeds: Optional[list[dict]] = None
    market_fallback_exchanges: Optional[list[str]] = None
    plan_rules: Optional[dict] = None
    plan_rules_1h: Optional[dict] = None
    enable_derivatives: Optional[bool] = None
    derivatives_veto_enabled: Optional[bool] = None
    engine_mode: Optional[str] = None


def _validate_rules(raw: Any, defaults: Dict[str, float], name: str) -> Dict[str, float]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail=f"{name} 必须是对象")
    validated = {}
    for key, value in raw.items():
        if key not in defaults:
            raise HTTPException(status_code=400, detail=f"未知 {name} 字段: {key}")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"{name}.{key} 必须是数字")
        if not math.isfinite(number):
            raise HTTPException(status_code=400, detail=f"{name}.{key} 必须是有限数字")
        validated[key] = number
    merged = dict(defaults)
    merged.update(validated)
    if merged["min_sl_dist_pct"] >= merged["max_sl_dist_pct"]:
        raise HTTPException(status_code=400, detail=f"{name}: min_sl_dist_pct 必须小于 max_sl_dist_pct")
    if merged["min_rr"] <= 0:
        raise HTTPException(status_code=400, detail=f"{name}: min_rr 必须大于 0")
    if not (0 < merged["max_loss_pct"] <= 100):
        raise HTTPException(status_code=400, detail=f"{name}: max_loss_pct 必须在 (0,100]")
    return validated


def _serialize(config: Dict[str, Any]) -> Dict[str, Any]:
    key = config.get("llm_api_key") or ""
    return {
        "llm_base_url": config.get("llm_base_url"),
        "llm_api_key": storage.mask_api_key(key) if key else "",
        "llm_model": config.get("llm_model"),
        "enable_ai": config.get("enable_ai", True),
        "symbols": config.get("symbols", []),
        "atr_sl_multiplier": config.get("atr_sl_multiplier", 1.5),
        "atr_tp_multiplier": config.get("atr_tp_multiplier", 3.0),
        "max_funding_rate_pct": config.get("max_funding_rate_pct", 0.05),
        "custom_rss_feeds": config.get("custom_rss_feeds", []),
        "market_fallback_exchanges": config.get("market_fallback_exchanges", []),
        "plan_rules": get_plan_rules("4h", config),
        "plan_rules_1h": get_plan_rules("1h", config),
        "enable_derivatives": config.get("enable_derivatives", True),
        "derivatives_veto_enabled": config.get("derivatives_veto_enabled", False),
        "engine_mode": config.get("engine_mode", "auto"),
    }


@router.get("/api/admin/config")
async def get_admin_config_v4(session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    return _serialize(storage.load_config())


@router.post("/api/admin/config")
async def update_admin_config_v4(data: V4ConfigUpdate, session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    updates: Dict[str, Any] = {}
    for field in (
        "llm_base_url", "llm_model", "enable_ai", "symbols",
        "atr_sl_multiplier", "atr_tp_multiplier", "max_funding_rate_pct",
        "custom_rss_feeds", "market_fallback_exchanges", "enable_derivatives",
        "derivatives_veto_enabled",
    ):
        value = getattr(data, field)
        if value is not None:
            updates[field] = value
    if data.llm_api_key and "*" not in data.llm_api_key:
        updates["llm_api_key"] = data.llm_api_key
    if data.plan_rules is not None:
        updates["plan_rules"] = _validate_rules(data.plan_rules, DEFAULT_PLAN_RULES_4H, "plan_rules")
    if data.plan_rules_1h is not None:
        updates["plan_rules_1h"] = _validate_rules(data.plan_rules_1h, DEFAULT_PLAN_RULES_1H, "plan_rules_1h")
    if data.engine_mode is not None:
        mode = data.engine_mode.strip().lower()
        if mode not in VALID_ENGINE_MODES:
            raise HTTPException(status_code=400, detail="engine_mode 必须为 legacy/v4/auto")
        updates["engine_mode"] = mode
    storage.update_config(updates)
    return {"success": True}
