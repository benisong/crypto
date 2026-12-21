"""自动试算已下单记录：每小时 1H 自动流水线结束后，检查 open 交易是否已触及止盈/止损。

规则（用户确认）：
- 用用户录入的实际成交价、止损、止盈（缺失回退计划价）
- 从开仓后下一根 30m 已收盘 K 线开始扫描到最新
- 触及止盈1 / 止损 → 自动补一条 close 事件并标为已平仓（auto_closed=1）
- 同一根 30m 同时触及止损和止盈 → 不自动平仓，sim_status=uncertain（前端显示"震荡熔断"）
- 已平仓（手动或自动）不再试算
"""
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pipeline.trade_ledger import apply_events, deviation, validate_event

logger = logging.getLogger(__name__)

TF_MS = 30 * 60 * 1000


def _parse_ms(value: Optional[str]) -> Optional[int]:
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)
    except Exception:
        return None


def _iso_from_ms(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _now_z() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def simulate_exit(
    direction: str,
    entry_price: float,
    stop_loss: float,
    take_profit_1: float,
    bars: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    按 30m K 线逐根判断先触及止损还是止盈1。
    bars: 按 open_time 升序，含 open_time/high/low。
    返回 {status: tp1/sl/uncertain/open, exit_price, exit_ts, r_multiple}
    """
    is_long = direction in ("long", "bullish")
    risk_dist = abs(entry_price - stop_loss)
    status = "open"
    exit_price: Optional[float] = None
    exit_ts: Optional[str] = None

    for bar in bars:
        high, low = float(bar["high"]), float(bar["low"])
        hit_sl = low <= stop_loss if is_long else high >= stop_loss
        hit_tp = high >= take_profit_1 if is_long else low <= take_profit_1
        bar_close_ms = int(bar["open_time"]) + TF_MS
        if hit_sl and hit_tp:
            status = "uncertain"
            exit_ts = _iso_from_ms(bar_close_ms)
            break
        if hit_sl:
            status = "sl"
            exit_price = float(stop_loss)
            exit_ts = _iso_from_ms(bar_close_ms)
            break
        if hit_tp:
            status = "tp1"
            exit_price = float(take_profit_1)
            exit_ts = _iso_from_ms(bar_close_ms)
            break

    r_multiple: Optional[float] = None
    if status == "tp1" and risk_dist > 0:
        r_multiple = round(abs(float(take_profit_1) - float(entry_price)) / risk_dist, 3)
    elif status == "sl":
        r_multiple = -1.0
    return {
        "status": status,
        "exit_price": exit_price,
        "exit_ts": exit_ts,
        "r_multiple": r_multiple,
    }


class TradeMonitorService:
    def __init__(self, db, clock=None):
        self.db = db
        self.clock = clock

    def _bars(self, symbol: str, start_ms: int) -> List[Dict[str, Any]]:
        rows = self.db.conn.execute(
            """
            SELECT open_time, high, low, close FROM klines_30m
            WHERE symbol = ? AND open_time >= ?
            ORDER BY open_time ASC
            """,
            (symbol, start_ms),
        ).fetchall()
        return [dict(r) for r in rows]

    def check_open_trades(self) -> Dict[str, Any]:
        now = _now_z()
        checked = auto_closed = uncertain = 0
        for trade in self.db.list_open_trades():
            trade_id = int(trade["id"])
            symbol = trade["symbol"]
            direction = trade["direction"]
            events = self.db.get_trade_events(trade_id)
            if not events:
                continue

            open_ev = events[0]
            planned = trade.get("planned") or {}
            entry_price = open_ev.get("price")
            stop_loss = open_ev.get("stop_loss") or planned.get("stop_loss")
            take_profit_1 = open_ev.get("take_profit_1") or planned.get("take_profit_1")
            if not entry_price or not stop_loss or not take_profit_1:
                # 缺少可试算的价位，不改变状态
                continue

            open_ms = _parse_ms(open_ev.get("ts") or trade.get("created_at"))
            if open_ms is None:
                continue
            start_ms = ((open_ms // TF_MS) + 1) * TF_MS
            bars = self._bars(symbol, start_ms)
            if not bars:
                self.db.update_trade_sim(trade_id, "open", now)
                checked += 1
                continue

            sim = simulate_exit(direction, float(entry_price), float(stop_loss), float(take_profit_1), bars)
            status = sim["status"]
            checked += 1

            if status in ("tp1", "sl"):
                note = "系统试算自动平仓：触及止盈1" if status == "tp1" else "系统试算自动平仓：触及止损"
                close_raw = {
                    "type": "close",
                    "price": sim["exit_price"],
                    "ts": sim["exit_ts"] or now,
                    "note": note,
                }
                try:
                    history = [
                        {k: v for k, v in e.items() if k not in ("seq", "recorded_at")}
                        for e in events
                    ]
                    prev = apply_events(direction, history)
                    norm = validate_event(close_raw, prev)
                    state = apply_events(direction, history + [norm])
                    dev = deviation(direction, planned, state)
                    self.db.append_trade_event(trade_id, norm, state, dev, now)
                    self.db.update_trade_sim(
                        trade_id, status, now,
                        sim_r=sim["r_multiple"],
                        sim_exit_price=sim["exit_price"],
                        auto_closed=True,
                        auto_closed_at=now,
                    )
                    auto_closed += 1
                    logger.info(f"[交易试算] #{trade_id} {symbol} 自动平仓：{status}")
                except Exception as exc:
                    logger.error(f"[交易试算] #{trade_id} 自动平仓失败: {exc}")
            elif status == "uncertain":
                uncertain += 1
                self.db.update_trade_sim(trade_id, "uncertain", now)
            else:
                self.db.update_trade_sim(trade_id, "open", now)

        return {"checked": checked, "auto_closed": auto_closed, "uncertain": uncertain}
