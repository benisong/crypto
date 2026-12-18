"""
指标函数与 V2 策略基础单元测试
"""
import pandas as pd
import pytest

from pipeline.math_engine import (
    _round_price,
    calculate_adx,
    calculate_atr,
    calculate_bollinger_bands,
    calculate_ema,
    calculate_macd,
    calculate_rsi,
)
from pipeline.strategy_4h1h import Strategy4H1H


def _make_ohlcv(base: float, step: float, n: int, tf_ms: int):
    rows = []
    ts = 1_700_000_000_000
    for i in range(n):
        price = base * (1 + step) ** i
        rows.append([
            ts + i * tf_ms,
            price * 0.999,
            price * 1.002,
            price * 0.998,
            price,
            1000.0,
        ])
    return rows


class FakeAggregator:
    def __init__(self, bars_4h, bars_1h):
        self.bars_4h = bars_4h
        self.bars_1h = bars_1h

    def get_multi_period_ohlcv(self, symbol, period, bars=120):
        if period == "4h":
            return self.bars_4h[-bars:] if bars else self.bars_4h
        if period == "1h":
            return self.bars_1h[-bars:] if bars else self.bars_1h
        return []


def test_indicator_functions_basic():
    rows = _make_ohlcv(20000, 0.002, 120, 3600_000)
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    ema = calculate_ema(df["close"], 21)
    rsi = calculate_rsi(df["close"], 14)
    macd_line, signal_line, hist = calculate_macd(df["close"])
    upper, middle, lower = calculate_bollinger_bands(df["close"], 20)
    atr = calculate_atr(df["high"], df["low"], df["close"], 14)
    adx = calculate_adx(df["high"], df["low"], df["close"], 14)

    assert ema.iloc[-1] > ema.iloc[0]
    assert 0 <= rsi.iloc[-1] <= 100
    assert len(macd_line) == len(signal_line) == len(hist) == len(df)
    assert upper.iloc[-1] >= middle.iloc[-1] >= lower.iloc[-1]
    assert atr.iloc[-1] > 0
    assert 0 <= adx.iloc[-1] <= 100


def test_indicator_causal_no_lookahead():
    rows = _make_ohlcv(20000, 0.002, 60, 3600_000)
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    full = df
    truncated = df.iloc[:-1]
    assert calculate_ema(full["close"], 21).iloc[-2] == pytest.approx(
        calculate_ema(truncated["close"], 21).iloc[-1]
    )
    assert calculate_rsi(full["close"], 14).iloc[-2] == pytest.approx(
        calculate_rsi(truncated["close"], 14).iloc[-1]
    )


def test_round_price_min_two_decimals():
    assert _round_price(0.5637) == 0.5637
    assert _round_price(1.2345) == round(1.2345, 3)
    assert _round_price(95123.4) == 95123.4


def test_v2_strategy_bullish_signal():
    bars_4h = _make_ohlcv(20000, 0.005, 200, 4 * 3600_000)
    bars_1h = _make_ohlcv(20000, 0.004, 120, 3600_000)
    strategy = Strategy4H1H(FakeAggregator(bars_4h, bars_1h))
    signal = strategy.generate_signal("BTC/USDT", 1.5, 3.0)

    assert "error" not in signal
    assert signal["direction_4h"]["direction"] == "bullish"
    assert signal["direction_4h"]["adx"] >= 20
    assert signal["risk_levels"]["stop_loss"] < signal["timing_1h"]["close"]
    assert signal["risk_levels"]["take_profit_1"] > signal["timing_1h"]["close"]
    assert signal["wait_for_pullback"] is True


def test_v2_strategy_bearish_signal():
    bars_4h = _make_ohlcv(20000, -0.005, 200, 4 * 3600_000)
    bars_1h = _make_ohlcv(20000, -0.004, 120, 3600_000)
    strategy = Strategy4H1H(FakeAggregator(bars_4h, bars_1h))
    signal = strategy.generate_signal("ETH/USDT", 1.5, 3.0)

    assert signal["direction_4h"]["direction"] == "bearish"
    assert signal["risk_levels"]["stop_loss"] > signal["timing_1h"]["close"]


def test_v2_strategy_insufficient_data_returns_error():
    bars_4h = _make_ohlcv(20000, 0.005, 100, 4 * 3600_000)
    bars_1h = _make_ohlcv(20000, 0.004, 120, 3600_000)
    strategy = Strategy4H1H(FakeAggregator(bars_4h, bars_1h))
    signal = strategy.generate_signal("BTC/USDT", 1.5, 3.0)
    assert "error" in signal
