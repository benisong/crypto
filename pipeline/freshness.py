"""K 线数据新鲜度检查（供流水线与按需分析接口共用）。"""
from datetime import datetime, timezone
from typing import Optional, Tuple

STALE_30M_CLOSE_AGE_SECONDS = 3 * 60 * 60


def latest_closed_30m_close_time(db, symbol: str) -> Optional[int]:
    """返回数据库中该币种最新 30m K 线的收盘时间（毫秒）。"""
    row = db.conn.execute(
        "SELECT MAX(open_time) AS t FROM klines_30m WHERE symbol = ?",
        (symbol,),
    ).fetchone()
    if row is None or row["t"] is None:
        return None
    return int(row["t"]) + 30 * 60 * 1000


def check_kline_freshness(
    db,
    symbol: str,
    now_ms: Optional[int] = None,
) -> Tuple[bool, Optional[str]]:
    """检查最新已收盘 30m K 线是否足够新（默认容忍 3 小时）。"""
    if now_ms is None:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    close_ms = latest_closed_30m_close_time(db, symbol)
    if close_ms is None:
        return False, "缺少 30m K 线数据"
    age_seconds = (now_ms - close_ms) / 1000
    if age_seconds > STALE_30M_CLOSE_AGE_SECONDS:
        hours = age_seconds / 3600
        return False, f"最新 30m K 线已过期（{hours:.1f} 小时前）"
    return True, None
