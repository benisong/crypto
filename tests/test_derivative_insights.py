"""衍生品解读规则模板测试。"""
from app.domain.rules import merge_derivatives_config
from app.domain.services.derivative_insights import build_derivative_insights

CFG = merge_derivatives_config({})


def test_all_six_items_present_with_full_snapshot():
    snap = {
        "funding_rate_pct": 0.01,
        "perp_change_24h_pct": 4.0,
        "open_interest_change_24h_pct": 12.0,
        "open_interest_change_pct": 1.0,
        "long_short_ratio": 1.3,
        "basis_pct": 0.1,
        "volume_ratio": 2.0,
    }
    out = build_derivative_insights(snap, CFG)
    keys = [i["key"] for i in out["items"]]
    assert keys == ["funding", "price_oi", "oi_short", "long_short_ratio", "basis", "volume_ratio"]
    assert all(i["meaning"] and i["reading"] and i["value"] for i in out["items"])
    assert out["summary"]["text"]


def test_missing_fields_are_skipped():
    out = build_derivative_insights({"funding_rate_pct": 0.01}, CFG)
    assert [i["key"] for i in out["items"]] == ["funding"]
    assert out["summary"]["tone"] in ("neutral", "bullish", "bearish", "risk")


def test_funding_crowded_thresholds():
    assert build_derivative_insights({"funding_rate_pct": 0.05}, CFG)["items"][0]["tone"] == "risk"
    assert build_derivative_insights({"funding_rate_pct": -0.05}, CFG)["items"][0]["tone"] == "risk"
    assert build_derivative_insights({"funding_rate_pct": 0.0}, CFG)["items"][0]["tone"] == "neutral"


def test_price_oi_quadrants():
    out = build_derivative_insights({"perp_change_24h_pct": 4, "open_interest_change_24h_pct": 12}, CFG)
    assert out["items"][0]["tone"] == "bullish"
    out = build_derivative_insights({"perp_change_24h_pct": 4, "open_interest_change_24h_pct": -12}, CFG)
    assert out["items"][0]["tone"] == "risk"
    out = build_derivative_insights({"perp_change_24h_pct": -4, "open_interest_change_24h_pct": 12}, CFG)
    assert out["items"][0]["tone"] == "bearish"
    out = build_derivative_insights({"perp_change_24h_pct": -4, "open_interest_change_24h_pct": -12}, CFG)
    assert out["items"][0]["tone"] == "bearish"


def test_basis_ratio_lsr_risk_and_summary():
    out = build_derivative_insights(
        {"basis_pct": 0.6, "volume_ratio": 6.0, "long_short_ratio": 2.5}, CFG
    )
    tones = {i["key"]: i["tone"] for i in out["items"]}
    assert tones["basis"] == "risk"
    assert tones["volume_ratio"] == "risk"
    assert tones["long_short_ratio"] == "risk"
    assert out["summary"]["tone"] == "risk"
    assert "风险" in out["summary"]["text"]


def test_summary_direction_when_no_risk():
    out = build_derivative_insights({"funding_rate_pct": 0.02, "basis_pct": 0.1}, CFG)
    assert out["summary"]["tone"] == "bullish"
