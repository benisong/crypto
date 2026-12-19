"""v4 应用配置、引擎模式与策略规则（配置加载适配）。"""
import os
from typing import Any, Dict, Optional

from app.domain.rules import (
    DEFAULT_DERIVATIVES_CONFIG,
    DEFAULT_PLAN_RULES_1H,
    DEFAULT_PLAN_RULES_4H,
    merge_derivatives_config,
    merge_plan_rules,
)
from storage import get_config_value, load_config as storage_load_config

ENGINE_LEGACY = "legacy"
ENGINE_V4 = "v4"
ENGINE_AUTO = "auto"
VALID_ENGINE_MODES = (ENGINE_LEGACY, ENGINE_V4, ENGINE_AUTO)


def resolve_engine_mode(explicit: Optional[str] = None) -> str:
    raw = explicit or os.environ.get("CRYPTO_ENGINE_MODE") or get_config_value("engine_mode", ENGINE_AUTO)
    mode = str(raw or ENGINE_AUTO).strip().lower()
    return mode if mode in VALID_ENGINE_MODES else ENGINE_AUTO


def get_plan_rules(mode: str, config: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    cfg = config if config is not None else storage_load_config()
    key = "plan_rules_1h" if mode == "1h" else "plan_rules"
    return merge_plan_rules(mode, cfg.get(key) or {})


def get_derivatives_config(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = config if config is not None else storage_load_config()
    return merge_derivatives_config(cfg)
