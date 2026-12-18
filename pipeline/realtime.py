"""实时参照价块构建（流水线主流程与按需分析接口共用）。"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional


def latest_closed_30m_close(db, symbol: str) -> Optional[float]:
    """数据库里最新一根已收盘 30m 的收盘价"""
    try:
        row = db.conn.execute(
            "SELECT close FROM klines_30m WHERE symbol = ? ORDER BY open_time DESC LIMIT 1",
            (symbol,),
        ).fetchone()
        return float(row["close"]) if row else None
    except Exception:
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def build_realtime_block(
    rt: Dict[str, Any],
    signal: Dict[str, Any],
    last_close: Optional[float],
) -> Dict[str, Any]:
    """
    组装实时参照价：价格、来源、时间、所属 30m 区间、相对关键位的位置。
    仅用于 1H/短期参照；4H 趋势始终基于 30m 聚合的已收盘 K 线。
    """
    now = datetime.now(timezone.utc)
    start = now.replace(minute=0 if now.minute < 30 else 30, second=0, microsecond=0)
    end = start + timedelta(minutes=30)

    price = float(rt["price"])
    t1 = signal.get("timing_1h") or {}
    rl = signal.get("risk_levels") or {}

    position: Dict[str, Any] = {}
    if last_close:
        position["vs_last_close_pct"] = round((price - last_close) / last_close * 100, 3)
    ema21 = t1.get("ema21")
    if ema21:
        position["vs_ema21_pct"] = round((price - ema21) / ema21 * 100, 3)
    bb_upper, bb_lower = t1.get("bb_upper"), t1.get("bb_lower")
    if bb_upper is not None and bb_lower is not None and bb_upper > bb_lower:
        pct_b = (price - bb_lower) / (bb_upper - bb_lower)
        position["bb_pct_b"] = round(pct_b, 3)
        position["bb_zone"] = (
            "下轨下方" if pct_b < 0
            else "下轨-中轨" if pct_b < 0.5
            else "中轨-上轨" if pct_b <= 1
            else "上轨上方"
        )
    for key, label in (
        ("stop_loss", "stop_loss"),
        ("take_profit_1", "tp1"),
        ("take_profit_2", "tp2"),
    ):
        level = rl.get(key)
        if level:
            position[f"vs_{label}_pct"] = round((price - level) / level * 100, 3)

    return {
        "price": price,
        "source": "ticker",
        "ts": rt.get("ts") or _now_iso(),
        "exchange": rt.get("exchange"),
        "kline_range": f"{start.strftime('%H:%M')}-{end.strftime('%H:%M')}",
        "position": position,
    }
