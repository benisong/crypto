"""
4H+1H 策略引擎：4H 定方向，1H 找时机
"""
from typing import Dict, List, Any
import math
import pandas as pd
import logging

from pipeline.math_engine import (
    _round_price,
    calculate_ema,
    calculate_rsi,
    calculate_macd,
    calculate_atr,
    calculate_adx,
    calculate_bollinger_bands,
)
from pipeline.kline_aggregator import KlineAggregator

logger = logging.getLogger(__name__)


class Strategy4H1H:
    def __init__(self, aggregator: KlineAggregator):
        self.aggregator = aggregator

    def detect_consolidation(self, ohlcv_1h: List[List]) -> Dict[str, Any]:
        """
        整理检测：MA 紧密排列 + 成交量萎缩
        """
        if not ohlcv_1h or len(ohlcv_1h) < 20:
            return {"is_consolidating": False}

        df = pd.DataFrame(
            ohlcv_1h, columns=["timestamp", "open", "high", "low", "close", "volume"]
        )

        # 计算 MA5/10/20
        df["ma5"] = df["close"].rolling(5).mean()
        df["ma10"] = df["close"].rolling(10).mean()
        df["ma20"] = df["close"].rolling(20).mean()
        df["volume_ma20"] = df["volume"].rolling(20).mean()

        latest = df.iloc[-1]

        if pd.isna(latest["ma20"]) or pd.isna(latest["ma10"]) or latest["ma10"] == 0:
            return {"is_consolidating": False}

        ma_range = abs(latest["ma20"] - latest["ma5"]) / latest["ma10"]
        is_tight = bool(pd.notna(ma_range) and ma_range < 0.02)

        volume_ma20 = latest["volume_ma20"]
        if pd.isna(volume_ma20) or volume_ma20 <= 0:
            volume_shrink = False
            volume_ratio = None
        else:
            volume_shrink = latest["volume"] < volume_ma20 * 0.7
            volume_ratio = float(latest["volume"] / volume_ma20)
            if not pd.notna(volume_ratio):
                volume_ratio = None

        is_consolidating = bool(is_tight and volume_shrink)

        return {
            "is_consolidating": is_consolidating,
            "ma_range_pct": float(ma_range * 100) if pd.notna(ma_range) else None,
            "volume_ratio": volume_ratio,
            "ma5": float(latest["ma5"]) if not pd.isna(latest["ma5"]) else None,
            "ma10": float(latest["ma10"]) if not pd.isna(latest["ma10"]) else None,
            "ma20": float(latest["ma20"]) if not pd.isna(latest["ma20"]) else None,
        }

    def analyze_4h_direction(self, symbol: str) -> Dict[str, Any]:
        """
        4H 周期：判断大方向（EMA21/55/144 排列 + ADX 趋势强度）
        """
        ohlcv_4h = self.aggregator.get_multi_period_ohlcv(symbol, "4h", bars=200)

        if not ohlcv_4h or len(ohlcv_4h) < 144:
            return {"direction": "neutral", "error": "Insufficient 4H data"}

        df = pd.DataFrame(
            ohlcv_4h, columns=["timestamp", "open", "high", "low", "close", "volume"]
        )

        # 计算指标
        df["ema21"] = calculate_ema(df["close"], 21)
        df["ema55"] = calculate_ema(df["close"], 55)
        df["ema144"] = calculate_ema(df["close"], 144)
        df["adx"] = calculate_adx(df["high"], df["low"], df["close"], 14)
        df["atr"] = calculate_atr(df["high"], df["low"], df["close"], 14)

        latest = df.iloc[-1]

        # EMA 排列判断
        ema_bullish = (
            latest["ema21"] > latest["ema55"] > latest["ema144"]
            if not pd.isna(latest["ema144"])
            else False
        )
        ema_bearish = (
            latest["ema21"] < latest["ema55"] < latest["ema144"]
            if not pd.isna(latest["ema144"])
            else False
        )

        # 趋势方向
        if ema_bullish and latest["adx"] >= 20:
            direction = "bullish"
        elif ema_bearish and latest["adx"] >= 20:
            direction = "bearish"
        else:
            direction = "neutral"

        return {
            "direction": direction,
            "ema21": float(latest["ema21"]) if not pd.isna(latest["ema21"]) else None,
            "ema55": float(latest["ema55"]) if not pd.isna(latest["ema55"]) else None,
            "ema144": float(latest["ema144"]) if not pd.isna(latest["ema144"]) else None,
            "adx": float(latest["adx"]) if not pd.isna(latest["adx"]) else None,
            "atr_4h": float(latest["atr"]) if not pd.isna(latest["atr"]) else None,
            "trend_strength": (
                "强"
                if latest["adx"] > 25
                else "中" if latest["adx"] > 20 else "弱"
            )
            if not pd.isna(latest["adx"])
            else "未知",
        }

    def analyze_1h_timing(self, symbol: str) -> Dict[str, Any]:
        """
        1H 周期：寻找入场时机（RSI、MACD、布林带位置）
        """
        ohlcv_1h = self.aggregator.get_multi_period_ohlcv(symbol, "1h", bars=120)

        if not ohlcv_1h or len(ohlcv_1h) < 21:
            return {"error": "Insufficient 1H data"}

        df = pd.DataFrame(
            ohlcv_1h, columns=["timestamp", "open", "high", "low", "close", "volume"]
        )

        # 计算指标
        df["rsi"] = calculate_rsi(df["close"], 14)
        df["ema21"] = calculate_ema(df["close"], 21)
        macd_line, signal_line, histogram = calculate_macd(df["close"])
        df["macd_hist"] = histogram

        upper, middle, lower = calculate_bollinger_bands(df["close"], 20)
        width = (upper - lower).replace(0, float("nan"))
        df["bb_pct_b"] = (df["close"] - lower) / width

        latest = df.iloc[-1]
        prev = df.iloc[-2] if len(df) > 1 else latest

        rsi_value = latest["rsi"]
        rsi_signal = (
            "oversold"
            if pd.notna(rsi_value) and rsi_value < 30
            else "overbought"
            if pd.notna(rsi_value) and rsi_value > 70
            else "neutral"
        )

        # MACD 柱状体斜率
        macd_slope = latest["macd_hist"] - prev["macd_hist"]
        if pd.isna(macd_slope):
            macd_signal = None
        else:
            macd_signal = "bullish" if macd_slope > 0 else "bearish"

        # 布林带位置
        bb_pct = latest["bb_pct_b"]
        if pd.isna(bb_pct):
            bb_position = None
        elif bb_pct < 0.2:
            bb_position = "lower"
        elif bb_pct > 0.8:
            bb_position = "upper"
        else:
            bb_position = "middle"

        # 整理检测
        consolidation = self.detect_consolidation(ohlcv_1h)

        return {
            "rsi": float(rsi_value) if pd.notna(rsi_value) else None,
            "rsi_signal": rsi_signal,
            "macd_hist": (
                float(latest["macd_hist"]) if pd.notna(latest["macd_hist"]) else None
            ),
            "macd_signal": macd_signal,
            "bb_pct_b": (
                float(bb_pct) if pd.notna(bb_pct) else None
            ),
            "bb_position": bb_position,
            # 布林带上下轨：供实时参照价计算当前 %B 区间使用
            "bb_upper": float(upper.iloc[-1]) if not pd.isna(upper.iloc[-1]) else None,
            "bb_lower": float(lower.iloc[-1]) if not pd.isna(lower.iloc[-1]) else None,
            "ema21": float(latest["ema21"]) if not pd.isna(latest["ema21"]) else None,
            "close": float(latest["close"]),
            "consolidation": consolidation,
        }

    def generate_signal(
        self, symbol: str, atr_sl_multiplier: float, atr_tp_multiplier: float
    ) -> Dict[str, Any]:
        """
        综合 4H + 1H 生成信号
        """
        # 4H 分析
        direction_4h = self.analyze_4h_direction(symbol)

        # 1H 分析
        timing_1h = self.analyze_1h_timing(symbol)

        if "error" in direction_4h or "error" in timing_1h:
            return {
                "symbol": symbol,
                "error": direction_4h.get("error") or timing_1h.get("error"),
            }

        # 使用 4H ATR 计算风险位
        atr_4h = direction_4h.get("atr_4h")
        close = timing_1h.get("close")

        if atr_4h is not None and close is not None and math.isfinite(atr_4h) and math.isfinite(close):
            if direction_4h["direction"] == "bullish":
                sl = close - atr_4h * atr_sl_multiplier
                tp1 = close + atr_4h * atr_tp_multiplier
                tp2 = close + atr_4h * atr_tp_multiplier * 1.5
            elif direction_4h["direction"] == "bearish":
                sl = close + atr_4h * atr_sl_multiplier
                tp1 = close - atr_4h * atr_tp_multiplier
                tp2 = close - atr_4h * atr_tp_multiplier * 1.5
            else:
                sl = tp1 = tp2 = None
        else:
            sl = tp1 = tp2 = None

        # 判断是否等回调
        wait_for_pullback = False
        rsi = timing_1h.get("rsi")
        ema21 = timing_1h.get("ema21")
        if close is not None and math.isfinite(close):
            if direction_4h["direction"] == "bullish":
                if (rsi is not None and rsi > 70) or (
                    ema21 is not None and ema21 > 0 and close > ema21 * 1.03
                ):
                    wait_for_pullback = True
            elif direction_4h["direction"] == "bearish":
                if (rsi is not None and rsi < 30) or (
                    ema21 is not None and ema21 > 0 and close < ema21 * 0.97
                ):
                    wait_for_pullback = True

        # 整理突破信号
        consolidation_breakout = False
        if timing_1h.get("consolidation", {}).get("is_consolidating"):
            if (
                direction_4h["direction"] == "bullish"
                and timing_1h["bb_position"] == "upper"
            ):
                consolidation_breakout = True
            elif (
                direction_4h["direction"] == "bearish"
                and timing_1h["bb_position"] == "lower"
            ):
                consolidation_breakout = True

        return {
            "symbol": symbol,
            "direction_4h": direction_4h,
            "timing_1h": timing_1h,
            "wait_for_pullback": wait_for_pullback,
            "consolidation_breakout": consolidation_breakout,
            "risk_levels": {
                "stop_loss": _round_price(sl),
                "take_profit_1": _round_price(tp1),
                "take_profit_2": _round_price(tp2),
            },
        }
