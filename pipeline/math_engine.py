"""
攻守平衡版四维量化引擎（严禁未来函数）
"""
import math
import numpy as np
import pandas as pd
from typing import Dict, List, Any, Tuple


def _round_price(value: float) -> float:
    """
    自适应精度四舍五入：保留 4 位有效数字，最少保留 2 位小数。
    避免低价币（SUI、DOGE 等）止盈 1 / 止盈 2 因固定 round(x,2) 而显示相同。
    示例：0.5637 → 0.5637，95123.4 → 95120.0，1.2345 → 1.235
    """
    if value == 0:
        return 0.0
    magnitude = math.floor(math.log10(abs(value)))
    decimals = max(2, 3 - magnitude)
    return round(value, decimals)


def calculate_ema(series: pd.Series, period: int) -> pd.Series:
    """计算 EMA"""
    return series.ewm(span=period, adjust=False).mean()


def calculate_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """RSI（Wilder 平滑，等价于经典 RSI）"""
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss
    rsi = 100 - 100 / (1 + rs)
    rsi = rsi.where(avg_loss != 0, 100.0)
    return rsi.where(~((avg_loss == 0) & (avg_gain == 0)), 50.0)


def calculate_macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> Tuple[pd.Series, pd.Series, pd.Series]:
    """计算 MACD"""
    ema_fast = calculate_ema(close, fast)
    ema_slow = calculate_ema(close, slow)
    macd_line = ema_fast - ema_slow
    signal_line = calculate_ema(macd_line, signal)
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def calculate_bollinger_bands(close: pd.Series, period: int = 20, std_dev: float = 2.0) -> Tuple[pd.Series, pd.Series, pd.Series]:
    """计算布林带"""
    sma = close.rolling(window=period).mean()
    std = close.rolling(window=period).std()
    upper = sma + (std * std_dev)
    lower = sma - (std * std_dev)
    return upper, sma, lower


def calculate_atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """ATR（Wilder 平滑）"""
    high_low = high - low
    high_close = (high - close.shift()).abs()
    low_close = (low - close.shift()).abs()
    ranges = pd.concat([high_low, high_close, low_close], axis=1)
    true_range = ranges.max(axis=1)
    return true_range.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def calculate_adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """
    ADX（标准 Wilder 口径）
    - +DM / -DM 互斥：只有较大的一方保留，另一侧清零
    - TR、DM、DX 均使用 Wilder 平滑（RMA）
    """
    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=high.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=high.index)

    high_low = high - low
    high_close = (high - close.shift()).abs()
    low_close = (low - close.shift()).abs()
    true_range = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)

    atr = true_range.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    atr = atr.replace(0, np.nan)

    plus_di = 100 * plus_dm.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean() / atr
    minus_di = 100 * minus_dm.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean() / atr

    di_sum = plus_di + minus_di
    dx = 100 * (plus_di - minus_di).abs() / di_sum.replace(0, np.nan)
    return dx.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def analyze_4h_trend(ohlcv: List[List]) -> Dict[str, Any]:
    """
    分析 4H 趋势结构
    - EMA21/55/144 排列
    - ADX 趋势强度
    """
    df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])

    # 计算 EMA
    df["ema21"] = calculate_ema(df["close"], 21)
    df["ema55"] = calculate_ema(df["close"], 55)
    df["ema144"] = calculate_ema(df["close"], 144)

    # 计算 ADX
    df["adx"] = calculate_adx(df["high"], df["low"], df["close"], 14)

    # 最新数据（已确认的K线）
    latest = df.iloc[-1]

    # EMA 排列
    ema_bullish = latest["ema21"] > latest["ema55"] > latest["ema144"]
    ema_bearish = latest["ema21"] < latest["ema55"] < latest["ema144"]

    # 趋势强度
    adx_value = latest["adx"]
    trend_strength = "强" if adx_value > 25 else "中" if adx_value > 20 else "弱"

    # 评分（-50 到 +50）
    score = 0
    if ema_bullish:
        score += 30
    elif ema_bearish:
        score -= 30

    # ADX 加成
    if adx_value > 25:
        score += 20 if ema_bullish else -20
    elif adx_value > 20:
        score += 10 if ema_bullish else -10

    return {
        "score": score,
        "ema21": float(latest["ema21"]),
        "ema55": float(latest["ema55"]),
        "ema144": float(latest["ema144"]),
        "adx": float(adx_value),
        "trend_strength": trend_strength,
        "structure": "多头排列" if ema_bullish else "空头排列" if ema_bearish else "震荡"
    }


def analyze_1h_momentum(ohlcv: List[List]) -> Dict[str, Any]:
    """
    分析 1H 动量与位置
    - RSI14
    - MACD 柱状体斜率
    - 布林带 %B
    """
    df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])

    # 计算指标
    df["rsi"] = calculate_rsi(df["close"], 14)
    df["ema21"] = calculate_ema(df["close"], 21)

    macd_line, signal_line, histogram = calculate_macd(df["close"])
    df["macd_hist"] = histogram

    upper, middle, lower = calculate_bollinger_bands(df["close"], 20)
    df["bb_pct_b"] = (df["close"] - lower) / (upper - lower)

    # 最新数据
    latest = df.iloc[-1]
    prev = df.iloc[-2]

    # RSI 评分
    rsi_value = latest["rsi"]
    rsi_score = 0
    if rsi_value < 30:
        rsi_score = 20  # 超卖
    elif rsi_value < 45:
        rsi_score = 10
    elif rsi_value > 70:
        rsi_score = -20  # 超买
    elif rsi_value > 55:
        rsi_score = -10

    # MACD 柱状体斜率
    macd_slope = latest["macd_hist"] - prev["macd_hist"]
    macd_score = 0
    if macd_slope > 0:
        macd_score = 15
    elif macd_slope < 0:
        macd_score = -15

    # 布林带位置
    bb_pct = latest["bb_pct_b"]
    bb_score = 0
    if bb_pct < 0.2:
        bb_score = 15  # 下轨附近
    elif bb_pct > 0.8:
        bb_score = -15  # 上轨附近

    # 总分（-50 到 +50）
    score = rsi_score + macd_score + bb_score
    score = max(-50, min(50, score))

    return {
        "score": score,
        "rsi": float(rsi_value),
        "macd_hist": float(latest["macd_hist"]),
        "bb_pct_b": float(bb_pct),
        "ema21": float(latest["ema21"]),
        "close": float(latest["close"])
    }


def analyze_volume_resonance(ohlcv: List[List]) -> Dict[str, Any]:
    """
    分析量价共振
    - 1H 成交量相对 20 周期均量比率
    """
    df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])

    df["volume_ma20"] = df["volume"].rolling(window=20).mean()

    latest = df.iloc[-1]
    volume_ratio = latest["volume"] / latest["volume_ma20"]

    # 评分（-20 到 +20）
    score = 0
    if volume_ratio > 1.5:
        score = 20  # 放量
    elif volume_ratio > 1.2:
        score = 10
    elif volume_ratio < 0.5:
        score = -10  # 缩量

    return {
        "score": score,
        "volume_ratio": float(volume_ratio)
    }


def analyze_derivatives_penalty(funding_rate: float, max_funding_pct: float) -> Dict[str, Any]:
    """
    衍生品拥挤度惩罚
    - 温和正费率不误伤（未超阈值一律 0 分）
    - 超过阈值后按超出倍数线性加码，最高扣 50 分
    """
    funding_pct = abs(funding_rate * 100)
    threshold = float(max_funding_pct)

    score = 0
    if threshold > 0 and funding_pct > threshold:
        # 超出倍数：1x 阈值 = 0 额外扣分，2x = 20 分，3x = 40 分，3.5x 封顶
        over = funding_pct / threshold - 1.0
        score = -int(min(50.0, over * 20.0))

    return {
        "score": score,
        "funding_rate_pct": float(funding_rate * 100),
        "is_crowded": threshold > 0 and funding_pct > threshold
    }


def calculate_entry_zone(close: float, ema21: float, atr: float, trend_direction: str) -> Dict[str, float]:
    """
    计算回调埋伏入场区间
    """
    if trend_direction == "bullish":
        # 多头趋势，等回踩
        entry_upper = ema21
        entry_lower = ema21 - atr * 0.5
    elif trend_direction == "bearish":
        # 空头趋势，等反弹
        entry_lower = ema21
        entry_upper = ema21 + atr * 0.5
    else:
        # 震荡，不给入场区间
        entry_upper = close
        entry_lower = close

    return {
        "entry_upper": _round_price(entry_upper),
        "entry_lower": _round_price(entry_lower)
    }


def calculate_risk_levels(close: float, atr: float, trend_direction: str, sl_multiplier: float, tp_multiplier: float) -> Dict[str, Any]:
    """
    计算止损位、止盈位、仓位建议
    """
    if trend_direction == "bullish":
        sl = close - atr * sl_multiplier
        tp1 = close + atr * tp_multiplier
        tp2 = close + atr * tp_multiplier * 1.5
    elif trend_direction == "bearish":
        sl = close + atr * sl_multiplier
        tp1 = close - atr * tp_multiplier
        tp2 = close - atr * tp_multiplier * 1.5
    else:
        # 震荡，不给出风险位
        return {
            "stop_loss": None,
            "take_profit_1": None,
            "take_profit_2": None,
            "risk_reward_ratio": None,
            "position_size": "仅观察"
        }

    # 计算盈亏比
    risk = abs(close - sl)
    reward = abs(tp1 - close)
    rr_ratio = reward / risk if risk > 0 else 0

    # 仓位建议
    if rr_ratio >= 2.5:
        position_size = "常规仓位"
    elif rr_ratio >= 1.5:
        position_size = "轻仓试探"
    else:
        position_size = "仅观察"

    return {
        "stop_loss": _round_price(sl),
        "take_profit_1": _round_price(tp1),
        "take_profit_2": _round_price(tp2),
        "risk_reward_ratio": round(rr_ratio, 2),
        "position_size": position_size
    }


def generate_signal(symbol: str, market_data: Dict[str, Any], atr_sl_multiplier: float, atr_tp_multiplier: float, max_funding_pct: float) -> Dict[str, Any]:
    """
    生成单个币种的量化信号
    """
    if not market_data["success"]:
        return {
            "symbol": symbol,
            "error": market_data.get("error", "数据采集失败")
        }

    # 四维分析
    trend_analysis = analyze_4h_trend(market_data["ohlcv_4h"])
    momentum_analysis = analyze_1h_momentum(market_data["ohlcv_1h"])
    volume_analysis = analyze_volume_resonance(market_data["ohlcv_1h"])
    derivatives_analysis = analyze_derivatives_penalty(market_data["funding_rate"], max_funding_pct)

    # 综合评分（-100 到 +100）
    total_score = (
        trend_analysis["score"] +
        momentum_analysis["score"] +
        volume_analysis["score"] +
        derivatives_analysis["score"]
    )

    # 确定趋势方向：以 4H 结构为基准，ADX 确认趋势有效性
    # （综合分只能调节力度，不能推翻结构本身——否则 1H 超卖抄底加分
    #   会把明确的空头结构"洗"成震荡，导致该埋伏的机会被敷衍掉）
    structure = trend_analysis["structure"]
    adx = trend_analysis["adx"]
    trend_direction = "neutral"
    if structure == "多头排列" and adx >= 20:
        trend_direction = "bullish"
    elif structure == "空头排列" and adx >= 20:
        trend_direction = "bearish"

    # 判断是否过度追高/追低
    close = momentum_analysis["close"]
    ema21_1h = momentum_analysis["ema21"]
    rsi = momentum_analysis["rsi"]

    # 计算 ATR（使用 1H）
    df_1h = pd.DataFrame(market_data["ohlcv_1h"], columns=["timestamp", "open", "high", "low", "close", "volume"])
    atr = calculate_atr(df_1h["high"], df_1h["low"], df_1h["close"], 14).iloc[-1]

    wait_for_pullback = False
    if trend_direction == "bullish" and (rsi > 70 or close > ema21_1h * 1.03):
        wait_for_pullback = True
    elif trend_direction == "bearish" and (rsi < 30 or close < ema21_1h * 0.97):
        wait_for_pullback = True

    # 确定状态标签
    if wait_for_pullback:
        if trend_direction == "bullish":
            status = "趋势偏多·等回踩关注"
        elif trend_direction == "bearish":
            status = "趋势偏空·等反弹关注"
        else:
            status = "观望"
    else:
        if total_score > 50:
            status = "强势看多"
        elif total_score > 20:
            status = "偏多"
        elif total_score < -50:
            status = "强势看空"
        elif total_score < -20:
            status = "偏空"
        else:
            status = "震荡观望"

    # 计算入场区间
    entry_zone = calculate_entry_zone(close, ema21_1h, atr, trend_direction) if wait_for_pullback else None

    # 计算风险位：震荡观望时强制清空，避免标签与建议矛盾
    if status == "震荡观望":
        risk_levels = {
            "stop_loss": None,
            "take_profit_1": None,
            "take_profit_2": None,
            "risk_reward_ratio": None,
            "position_size": "空仓观望"
        }
    else:
        risk_levels = calculate_risk_levels(close, atr, trend_direction, atr_sl_multiplier, atr_tp_multiplier)

    # 获取最近 24 根 1H K线用于前端绘图
    recent_1h = df_1h.tail(24)[["timestamp", "close"]].values.tolist()
    recent_ema21 = calculate_ema(df_1h["close"], 21).tail(24).values.tolist()

    chart_data = [
        {"timestamp": int(row[0]), "close": float(row[1]), "ema21": float(ema)}
        for row, ema in zip(recent_1h, recent_ema21)
    ]

    return {
        "symbol": symbol,
        "data_source": market_data.get("exchange", "binance"),
        "status": status,
        "total_score": total_score,
        "current_price": float(close),
        "wait_for_pullback": wait_for_pullback,
        "entry_zone": entry_zone,
        "risk_levels": risk_levels,
        "analysis": {
            "trend_4h": trend_analysis,
            "momentum_1h": momentum_analysis,
            "volume": volume_analysis,
            "derivatives": derivatives_analysis
        },
        "chart_data": chart_data,
        "last_updated": market_data.get("collected_at")
    }
