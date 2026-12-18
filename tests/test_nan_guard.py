import json
import math
from datetime import datetime, timezone

import pytest
import pandas as pd

import pipeline.collectors as collectors
import pipeline.ai_cache_manager as ai_cache_manager
from pipeline.kline_aggregator import KlineAggregator
from pipeline.math_engine import calculate_ema
from pipeline.runner import latest_closed_30m_close
from pipeline.strategy_4h1h import Strategy4H1H
from json_utils import sanitize_json
from tests.test_e2e import _patch_pipeline


class ConstantAggregator:
    def __init__(self, n_4h=200, n_1h=120):
        self.n_4h = n_4h
        self.n_1h = n_1h

    def get_multi_period_ohlcv(self, symbol, period, bars=120):
        n = self.n_4h if period == "4h" else self.n_1h
        ts = 1_700_000_000_000
        tf = 4 * 3600_000 if period == "4h" else 3600_000
        rows = []
        for i in range(n):
            rows.append([ts + i * tf, 100.0, 100.0, 100.0, 100.0, 0.0])
        return rows


def test_constant_price_and_zero_volume_produce_none_not_nan():
    strategy = Strategy4H1H(ConstantAggregator())
    signal = strategy.generate_signal("BTC/USDT", 1.5, 3.0)
    assert "error" not in signal
    t1 = signal["timing_1h"]
    assert t1["bb_pct_b"] is None
    assert t1["bb_position"] is None
    assert t1["consolidation"]["volume_ratio"] is None
    assert signal["risk_levels"]["stop_loss"] is None
    sanitized = sanitize_json(signal)
    text = json.dumps(sanitized, allow_nan=False)
    assert "NaN" not in text and "Infinity" not in text


def test_sanitize_json_and_atomic_write_replace_nan(tmp_path):
    from pipeline.runner import atomic_write_json

    path = tmp_path / "out.json"
    atomic_write_json(path, {"a": float("nan"), "b": float("inf"), "c": [float("-inf"), 1.0]})
    text = path.read_text(encoding="utf-8")
    assert "NaN" not in text and "Infinity" not in text
    data = json.loads(text)
    assert data == {"a": None, "b": None, "c": [None, 1.0]}


def test_position_planner_handles_none_adx_and_missing():
    from pipeline.position_planner import compute_plan

    doc = {
        "version": 1,
        "generated_at": "2099-01-01T00:00:00Z",
        "signals": {
            "BTC/USDT": {
                "direction_4h": {"direction": "bullish", "adx": None},
                "timing_1h": {"close": 100.0, "ema21": 99.0},
                "wait_for_pullback": False,
                "risk_levels": {"stop_loss": 97.0, "take_profit_1": 106.0, "take_profit_2": 109.0},
            }
        },
    }
    plan = compute_plan(doc, {"BTC/USDT": 100.0}, 1000, 10)
    assert plan["decision"] == "no_trade"
    assert "趋势强度" in plan["skips"][0]["reasons"][0]
