import pytest

from pipeline.position_planner import DEFAULT_RULES, compute_plan, merge_rules


def _sig(direction="bullish", close=100.0, sl=97.0, tp1=106.0, tp2=109.0,
         adx=30.0, ema21=99.0, wait=False):
    return {
        "symbol": "X/USDT",
        "direction_4h": {"direction": direction, "adx": adx},
        "timing_1h": {"close": close, "ema21": ema21},
        "wait_for_pullback": wait,
        "risk_levels": {"stop_loss": sl, "take_profit_1": tp1, "take_profit_2": tp2},
    }


def _doc(**sigs):
    return {"version": 7, "generated_at": "2026-12-17T00:00:00Z", "signals": sigs}


def test_long_market_plan_sizes_by_live_price():
    r = compute_plan(_doc(**{"BTC/USDT": _sig()}), {"BTC/USDT": 100.0}, 1000, 10)
    b = r["best"]
    assert r["decision"] == "trade"
    assert b["entry_type"] == "market" and b["entry_price"] == 100.0
    # 默认 3% 保证金 = 30，名义 300，止损距离 3% → 亏 9（< 5% 上限 50）
    assert b["margin"] == 30.0 and b["notional"] == 300.0
    assert b["max_loss"] == pytest.approx(9.0)
    assert b["rr"] == 2.0


def test_live_price_through_stop_loss_is_rejected():
    r = compute_plan(_doc(**{"BTC/USDT": _sig()}), {"BTC/USDT": 96.5}, 1000, 10)
    assert r["decision"] == "no_trade"
    assert "已越过止损" in r["skips"][0]["reasons"][0]


def test_short_live_price_through_stop_loss_is_rejected():
    s = _sig("bearish", sl=103.0, tp1=94.0, tp2=91.0, ema21=101.0)
    r = compute_plan(_doc(**{"ETH/USDT": s}), {"ETH/USDT": 103.5}, 1000, 10)
    assert r["decision"] == "no_trade"


def test_live_price_reached_tp1_is_rejected():
    r = compute_plan(_doc(**{"BTC/USDT": _sig()}), {"BTC/USDT": 106.5}, 1000, 10)
    assert "止盈1" in r["skips"][0]["reasons"][0]


def test_rr_recomputed_from_live_price():
    # 现价涨到 103.5：止损距离 6.5 (6.3%) → 波动过大；盈亏比 2.5/6.5 < 1.5
    r = compute_plan(_doc(**{"BTC/USDT": _sig()}), {"BTC/USDT": 103.5}, 1000, 10)
    reasons = " ".join(r["skips"][0]["reasons"])
    assert "盈亏比" in reasons


def test_wait_for_pullback_becomes_limit_at_ema21():
    s = _sig(sl=96.0, tp1=106.0, ema21=99.0, wait=True)
    r = compute_plan(_doc(**{"BTC/USDT": s}), {"BTC/USDT": 100.0}, 1000, 10)
    b = r["best"]
    assert b["entry_type"] == "limit" and b["entry_price"] == 99.0
    assert b["rr"] == pytest.approx(7 / 3, rel=1e-2)


def test_wait_for_pullback_without_valid_ema_is_skipped():
    s = _sig(wait=True, ema21=96.0)  # EMA21 低于止损
    r = compute_plan(_doc(**{"BTC/USDT": s}), {"BTC/USDT": 100.0}, 1000, 10)
    assert r["decision"] == "no_trade"


def test_low_adx_and_neutral_skipped():
    doc = _doc(**{"A/USDT": _sig(adx=21), "B/USDT": _sig(direction="neutral")})
    r = compute_plan(doc, {"A/USDT": 100.0, "B/USDT": 100.0}, 1000, 10)
    assert r["decision"] == "no_trade" and len(r["skips"]) == 2


def test_loss_cap_reduces_margin_and_rejects_high_leverage():
    r = compute_plan(_doc(**{"BTC/USDT": _sig()}), {"BTC/USDT": 100.0}, 1000, 50)
    b = r["best"]  # 3% 保证金 * 50x * 3% = 4.5% → 未触发上限
    assert not b["capped"]
    r = compute_plan(_doc(**{"BTC/USDT": _sig()}), {"BTC/USDT": 100.0}, 1000, 100)
    assert r["best"]["capped"] and r["best"]["max_loss"] == pytest.approx(50.0)
    r = compute_plan(_doc(**{"BTC/USDT": _sig()}), {"BTC/USDT": 100.0}, 1000, 200)
    assert r["decision"] == "no_trade" and "杠杆" in r["skips"][0]["reasons"][0]


def test_missing_live_price_and_stale_signal():
    r = compute_plan(_doc(**{"BTC/USDT": _sig()}), {"BTC/USDT": None}, 1000, 10)
    assert r["decision"] == "no_trade"
    r = compute_plan(_doc(**{"BTC/USDT": _sig()}), {"BTC/USDT": 100.0}, 1000, 10,
                     signal_age_minutes=300)
    assert r["decision"] == "no_trade" and r["warnings"] and r["candidates"]


def test_market_preferred_over_limit_then_adx():
    doc = _doc(**{
        "A/USDT": _sig(adx=40, sl=96.0, wait=True),
        "B/USDT": _sig(adx=28),
        "C/USDT": _sig(adx=35),
    })
    r = compute_plan(doc, {"A/USDT": 100.0, "B/USDT": 100.0, "C/USDT": 100.0}, 1000, 10)
    assert [p["symbol"] for p in r["candidates"]] == ["C/USDT", "B/USDT", "A/USDT"]


def test_merge_rules_ignores_unknown_and_bad_values():
    r = merge_rules({"min_adx": "20", "bogus": 1, "min_rr": "x"})
    assert r["min_adx"] == 20.0 and "bogus" not in r and r["min_rr"] == DEFAULT_RULES["min_rr"]
