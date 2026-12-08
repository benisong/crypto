"""
量化引擎单元测试：攻守平衡、无未来函数、风控点位
"""
import pandas as pd

from pipeline.math_engine import (
    analyze_4h_trend,
    analyze_derivatives_penalty,
    analyze_1h_momentum,
    calculate_entry_zone,
    calculate_risk_levels,
    generate_signal,
)


def _series(base: float, step: float, n: int = 120, last_volume_mult: float = 2.0):
    rows = []
    ts = 1_700_000_000_000
    for i in range(n):
        price = base * (1 + step) ** i
        rows.append([
            ts + i * 3_600_000,
            price * 0.999,
            price * 1.002,
            price * 0.998,
            price,
            1000.0 if i < n - 1 else 1000.0 * last_volume_mult,
        ])
    return rows


def test_4h_bullish_structure():
    result = analyze_4h_trend(_series(20000, 0.005))
    assert result["structure"] == "多头排列"
    assert result["score"] > 0


def test_4h_bearish_structure():
    result = analyze_4h_trend(_series(20000, -0.005))
    assert result["structure"] == "空头排列"
    assert result["score"] < 0


def test_entry_zone_bullish_pullback():
    zone = calculate_entry_zone(close=105.0, ema21=100.0, atr=4.0, trend_direction="bullish")
    assert zone["entry_upper"] == 100.0
    assert zone["entry_lower"] == 98.0
    assert zone["entry_lower"] < zone["entry_upper"]


def test_risk_levels_bullish():
    levels = calculate_risk_levels(close=100.0, atr=2.0, trend_direction="bullish",
                                   sl_multiplier=1.5, tp_multiplier=3.0)
    assert levels["stop_loss"] == 97.0
    assert levels["take_profit_1"] == 106.0
    assert levels["take_profit_2"] == 109.0
    assert levels["risk_reward_ratio"] == 2.0
    assert levels["position_size"] == "轻仓试探"


def test_risk_levels_neutral_has_no_levels():
    levels = calculate_risk_levels(100.0, 2.0, "neutral", 1.5, 3.0)
    assert levels["stop_loss"] is None
    assert levels["position_size"] == "仅观察"


def test_funding_penalty_only_above_threshold():
    calm = analyze_derivatives_penalty(0.0002, 0.05)   # 0.02% < 0.05%
    assert calm["score"] == 0
    assert calm["is_crowded"] is False

    hot = analyze_derivatives_penalty(0.0015, 0.05)    # 0.15% > 0.05%
    assert hot["score"] < 0
    assert hot["is_crowded"] is True


def test_overbought_uptrend_gives_pullback_label_not_neutral():
    """
    4H 明确多头 + 1H 严重超买时：
    必须给出「趋势偏多·等回踩关注」+ 入场区间，而不是「观望」
    """
    market_data = {
        "symbol": "BTC/USDT",
        "success": True,
        "ohlcv_4h": _series(20000, 0.005),
        "ohlcv_1h": _series(20000, 0.004),
        "funding_rate": 0.0001,
        "open_interest": 1.0,
        "volume_24h": 1.0,
        "last_price": 1.0,
    }

    signal = generate_signal("BTC/USDT", market_data, 1.5, 3.0, 0.05)

    assert signal["wait_for_pullback"] is True
    assert signal["status"] == "趋势偏多·等回踩关注"
    assert signal["entry_zone"] is not None
    assert signal["entry_zone"]["entry_lower"] < signal["entry_zone"]["entry_upper"]
    assert signal["risk_levels"]["stop_loss"] is not None
    assert signal["risk_levels"]["risk_reward_ratio"] > 0

    # 绘图数据：最近 24 根
    assert len(signal["chart_data"]) == 24
    assert {"timestamp", "close", "ema21"} <= set(signal["chart_data"][0])


def test_overbought_downtrend_gives_rebound_label():
    market_data = {
        "symbol": "ETH/USDT",
        "success": True,
        "ohlcv_4h": _series(20000, -0.005),
        "ohlcv_1h": _series(20000, -0.004),
        "funding_rate": 0.0001,
        "open_interest": 1.0,
        "volume_24h": 1.0,
        "last_price": 1.0,
    }
    signal = generate_signal("ETH/USDT", market_data, 1.5, 3.0, 0.05)
    assert signal["status"] == "趋势偏空·等反弹关注"
    assert signal["risk_levels"]["stop_loss"] > signal["current_price"]


def test_no_lookahead_uses_only_closed_candles():
    """
    只改动最后一根 K 线的收盘价，不应影响基于倒数第二根计算的结果中
    本应"已确认"的部分：这里验证指标序列在最后两点之间不会出现
    NaN 或用到未来数据（EMA/RSI 均为右对齐滚动计算）。
    """
    full = _series(20000, 0.002, n=60)
    truncated = full[:-1]

    full_signal = generate_signal(
        "BTC/USDT",
        {"symbol": "BTC/USDT", "success": True, "ohlcv_4h": full,
         "ohlcv_1h": full, "funding_rate": 0.0, "open_interest": 0,
         "volume_24h": 0, "last_price": 0},
        1.5, 3.0, 0.05,
    )
    truncated_signal = generate_signal(
        "BTC/USDT",
        {"symbol": "BTC/USDT", "success": True, "ohlcv_4h": truncated,
         "ohlcv_1h": truncated, "funding_rate": 0.0, "open_interest": 0,
         "volume_24h": 0, "last_price": 0},
        1.5, 3.0, 0.05,
    )

    # 用完整数据的倒数第二根 EMA21 与截断数据的最后一根 EMA21 比较
    full_ema_at_prev = full_signal["chart_data"][-2]["ema21"]
    trunc_ema_at_last = truncated_signal["chart_data"][-1]["ema21"]
    assert abs(full_ema_at_prev - trunc_ema_at_last) < 1e-6


def test_failed_market_data_returns_error():
    signal = generate_signal("X/USDT", {"symbol": "X/USDT", "success": False, "error": "boom"},
                             1.5, 3.0, 0.05)
    assert "error" in signal
    assert signal["error"] == "boom"
