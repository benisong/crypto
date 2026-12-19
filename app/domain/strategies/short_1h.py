"""Pure 1H short-term trend strategy."""
from typing import Any, Dict

import pandas as pd

from app.domain.indicators import adx, atr, bollinger, ema, macd, round_price, rsi


def _finite(value):
    return value is not None and pd.notna(value)


class Short1HStrategy:
    mode = "1h"

    def __init__(self, aggregator):
        self.aggregator = aggregator

    def generate_signal(
        self, symbol: str, atr_sl_multiplier: float, atr_tp_multiplier: float
    ) -> Dict[str, Any]:
        ohlcv = self.aggregator.get_multi_period_ohlcv(symbol, "1h", bars=200)
        if not ohlcv or len(ohlcv) < 60:
            return {"symbol": symbol, "strategy_mode": "1h", "error": "Insufficient 1H data"}

        df = pd.DataFrame(
            ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"]
        )
        df["ema9"] = ema(df["close"], 9)
        df["ema21"] = ema(df["close"], 21)
        df["ema55"] = ema(df["close"], 55)
        df["adx"] = adx(df["high"], df["low"], df["close"], 14)
        df["rsi"] = rsi(df["close"], 14)
        _, _, hist = macd(df["close"])
        df["macd_hist"] = hist
        upper, _, lower = bollinger(df["close"], 20, 2.0)
        width = (upper - lower).replace(0, float("nan"))
        df["bb_pct_b"] = (df["close"] - lower) / width
        df["atr"] = atr(df["high"], df["low"], df["close"], 14)
        df["vol_ma20"] = df["volume"].rolling(20).mean()
        df["ma5"] = df["close"].rolling(5).mean()
        df["ma10"] = df["close"].rolling(10).mean()
        df["ma20"] = df["close"].rolling(20).mean()

        latest = df.iloc[-1]
        prev = df.iloc[-2]

        bullish = latest["ema9"] > latest["ema21"] > latest["ema55"]
        bearish = latest["ema9"] < latest["ema21"] < latest["ema55"]
        adx_value = latest["adx"]
        reasons = []
        if pd.notna(adx_value) and adx_value >= 20 and bullish:
            direction = "bullish"
            reasons.append("1H EMA9>EMA21>EMA55 且 ADX>=20")
        elif pd.notna(adx_value) and adx_value >= 20 and bearish:
            direction = "bearish"
            reasons.append("1H EMA9<EMA21<EMA55 且 ADX>=20")
        else:
            direction = "neutral"
            reasons.append("1H 均线排列不满足或 ADX<20")

        rsi_value = latest["rsi"]
        rsi_signal = (
            "oversold" if pd.notna(rsi_value) and rsi_value < 30
            else "overbought" if pd.notna(rsi_value) and rsi_value > 70
            else "neutral"
        )
        slope = latest["macd_hist"] - prev["macd_hist"]
        macd_signal = None if pd.isna(slope) else ("bullish" if slope > 0 else "bearish")
        bb_pct = latest["bb_pct_b"]
        if pd.isna(bb_pct):
            bb_position = None
        elif bb_pct < 0.2:
            bb_position = "lower"
        elif bb_pct > 0.8:
            bb_position = "upper"
        else:
            bb_position = "middle"

        close = float(latest["close"])
        ema21 = float(latest["ema21"]) if pd.notna(latest["ema21"]) else None
        wait_for_pullback = False
        if ema21:
            if direction == "bullish" and (
                (pd.notna(rsi_value) and rsi_value > 70) or close > ema21 * 1.03
            ):
                wait_for_pullback = True
            elif direction == "bearish" and (
                (pd.notna(rsi_value) and rsi_value < 30) or close < ema21 * 0.97
            ):
                wait_for_pullback = True

        atr_value = latest["atr"]
        sl = tp1 = tp2 = None
        if pd.notna(atr_value) and atr_value > 0:
            if direction == "bullish":
                sl = close - atr_value * atr_sl_multiplier
                tp1 = close + atr_value * atr_tp_multiplier
                tp2 = close + atr_value * atr_tp_multiplier * 1.5
            elif direction == "bearish":
                sl = close + atr_value * atr_sl_multiplier
                tp1 = close - atr_value * atr_tp_multiplier
                tp2 = close - atr_value * atr_tp_multiplier * 1.5

        ma20 = latest["ma20"]
        ma10 = latest["ma10"]
        ma5 = latest["ma5"]
        ma_range = None
        if pd.notna(ma20) and pd.notna(ma10) and ma10 != 0:
            ma_range = abs(ma20 - ma5) / ma10 * 100
        vol_ma20 = latest["vol_ma20"]
        volume_ratio = None
        if pd.notna(vol_ma20) and vol_ma20 > 0:
            volume_ratio = float(latest["volume"] / vol_ma20)
        is_consolidating = bool(
            ma_range is not None and ma_range < 2.0 and volume_ratio is not None and volume_ratio < 0.7
        )
        consolidation_breakout = bool(
            is_consolidating
            and (
                (direction == "bullish" and bb_position == "upper")
                or (direction == "bearish" and bb_position == "lower")
            )
        )
        trend_strength = (
            "强" if pd.notna(adx_value) and adx_value > 25
            else "中" if pd.notna(adx_value) and adx_value > 20
            else "弱"
        )

        return {
            "symbol": symbol,
            "strategy_mode": "1h",
            "direction": {
                "direction": direction,
                "ema9": float(latest["ema9"]),
                "ema21": float(latest["ema21"]),
                "ema55": float(latest["ema55"]),
                "adx": float(adx_value) if pd.notna(adx_value) else None,
                "atr": float(atr_value) if pd.notna(atr_value) else None,
                "trend_strength": trend_strength,
                "structure": "多头排列" if bullish else "空头排列" if bearish else "震荡",
                "reasons": reasons,
            },
            "timing_1h": {
                "rsi": float(rsi_value) if pd.notna(rsi_value) else None,
                "rsi_signal": rsi_signal,
                "macd_hist": float(latest["macd_hist"]) if pd.notna(latest["macd_hist"]) else None,
                "macd_signal": macd_signal,
                "bb_pct_b": float(bb_pct) if pd.notna(bb_pct) else None,
                "bb_position": bb_position,
                "bb_upper": float(upper.iloc[-1]) if pd.notna(upper.iloc[-1]) else None,
                "bb_lower": float(lower.iloc[-1]) if pd.notna(lower.iloc[-1]) else None,
                "ema21": ema21,
                "close": close,
                "consolidation": {
                    "is_consolidating": is_consolidating,
                    "ma_range_pct": ma_range,
                    "volume_ratio": volume_ratio,
                },
            },
            "wait_for_pullback": wait_for_pullback,
            "consolidation_breakout": consolidation_breakout,
            "risk_levels": {
                "stop_loss": round_price(sl),
                "take_profit_1": round_price(tp1),
                "take_profit_2": round_price(tp2),
            },
            "trend_conflict": False,
        }
