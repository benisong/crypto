"""4H swing strategy adapter: delegates to existing strategy and adds conflict warning."""
from typing import Any, Dict


class Swing4HStrategy:
    mode = "4h"

    def __init__(self, delegate):
        self.delegate = delegate

    def generate_signal(
        self, symbol: str, atr_sl_multiplier: float, atr_tp_multiplier: float
    ) -> Dict[str, Any]:
        signal = self.delegate.generate_signal(symbol, atr_sl_multiplier, atr_tp_multiplier)
        if "error" in signal:
            signal.setdefault("strategy_mode", "4h")
            return signal

        direction = (signal.get("direction_4h") or {}).get("direction")
        timing = signal.get("timing_1h") or {}
        close = timing.get("close")
        ema21 = timing.get("ema21")
        rsi = timing.get("rsi")
        macd_sig = timing.get("macd_signal")

        conflict = False
        reason = ""
        if direction == "bearish" and close is not None and ema21:
            if close > ema21 * 1.02 or (macd_sig == "bullish" and rsi is not None and rsi > 55):
                conflict = True
                reason = "4H 空头但 1H 强势上涨，趋势冲突"
        elif direction == "bullish" and close is not None and ema21:
            if close < ema21 * 0.98 or (macd_sig == "bearish" and rsi is not None and rsi < 45):
                conflict = True
                reason = "4H 多头但 1H 强势下跌，趋势冲突"

        signal["strategy_mode"] = "4h"
        signal["trend_conflict"] = conflict
        if conflict:
            signal["conflict_reason"] = reason
        return signal
