"""Trade service: validate and atomically persist system plan + actual trade."""
import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from json_utils import sanitize_json


class TradeValidationError(ValueError):
    pass


class PlanNotFoundError(KeyError):
    pass


def _now_z() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _dumps(obj: Any) -> str:
    return json.dumps(sanitize_json(obj), ensure_ascii=False, default=str)


class TradeService:
    def __init__(self, db):
        self.db = db

    def _planned_from_plan(self, plan_id: int, symbol: str) -> Dict[str, Any]:
        row = self.db.get_trade_plan(plan_id)
        if not row:
            raise PlanNotFoundError(f"计划 #{plan_id} 不存在")
        result = json.loads(row["result_json"])
        for c in [result.get("best")] + list(result.get("candidates") or []):
            if c and c.get("symbol") == symbol:
                planned = {
                    k: c.get(k)
                    for k in (
                        "entry_type", "entry_price", "stop_loss", "take_profit_1",
                        "take_profit_2", "qty", "margin", "max_loss", "live_price",
                    )
                }
                planned["direction"] = c.get("direction")
                return planned
        raise TradeValidationError(f"计划 #{plan_id} 中不包含币种 {symbol}")

    @staticmethod
    def _validate_direction(direction: str, planned: Dict[str, Any]):
        plan_dir = planned.get("direction")
        expected = "long" if plan_dir == "bullish" else "short" if plan_dir == "bearish" else None
        if expected and direction != expected:
            raise TradeValidationError(f"交易方向 {direction} 与计划方向 {plan_dir} 不一致")

    def create(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        from pipeline.trade_ledger import LedgerError, apply_events, deviation, validate_event

        symbol = str(payload.get("symbol") or "").strip().upper()
        direction = payload.get("direction")
        leverage = payload.get("leverage")
        note = payload.get("note")
        open_payload = payload.get("open") or {}
        plan_id = payload.get("plan_id")
        embedded_plan = payload.get("plan")
        plan_created_at = payload.get("plan_created_at")

        if not symbol:
            raise TradeValidationError("symbol 不能为空")
        if leverage is not None and not (0 < float(leverage) <= 200):
            raise TradeValidationError("leverage 必须在 (0, 200] 范围内")
        if note is not None and len(str(note)) > 500:
            raise TradeValidationError("note 不能超过 500 字符")

        now = _now_z()
        try:
            ev = validate_event(
                {**open_payload, "type": "open", "ts": open_payload.get("ts") or now}, None
            )
            state = apply_events(direction, [ev])
        except LedgerError as exc:
            raise TradeValidationError(str(exc)) from exc

        if embedded_plan and not plan_id:
            return self._create_with_embedded_plan(
                embedded_plan, plan_created_at, symbol, direction, leverage, note,
                ev, state, now,
            )

        if plan_id:
            planned = self._planned_from_plan(int(plan_id), symbol)
            self._validate_direction(direction, planned)
        else:
            planned = {}
        dev = deviation(direction, planned, state)
        trade_id = self.db.create_trade(
            int(plan_id) if plan_id else None,
            symbol, direction, leverage, note, planned, ev, state, dev, now,
        )
        return self.db.get_trade(trade_id)

    def _create_with_embedded_plan(
        self,
        plan: Dict[str, Any],
        plan_created_at: Optional[str],
        symbol: str,
        direction: str,
        leverage: Optional[float],
        note: Optional[str],
        ev: Dict[str, Any],
        state: Dict[str, Any],
        now: str,
    ) -> Dict[str, Any]:
        from pipeline.trade_ledger import deviation

        candidates = [plan.get("best")] + list(plan.get("candidates") or [])
        chosen = None
        for c in candidates:
            if c and c.get("symbol") == symbol:
                chosen = c
                break
        if chosen is None:
            raise TradeValidationError(f"系统计划中不包含币种 {symbol}")
        planned = {
            k: chosen.get(k)
            for k in (
                "entry_type", "entry_price", "stop_loss", "take_profit_1",
                "take_profit_2", "qty", "margin", "max_loss", "live_price",
            )
        }
        planned["direction"] = chosen.get("direction")
        self._validate_direction(direction, planned)
        dev = deviation(direction, planned, state)

        inputs = plan.get("inputs") or {}
        if not {"balance", "leverage", "margin_pct"} <= set(inputs):
            raise TradeValidationError("系统计划缺少 inputs 字段")
        mode = plan.get("strategy_mode") or "4h"
        created_at = plan_created_at or plan.get("created_at") or now
        plan_record = dict(plan)
        plan_record["created_at"] = created_at
        plan_record["strategy_mode"] = mode
        plan_record["source"] = "quick_refresh"
        plan_record["saved_at"] = now

        with self.db.immediate_transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO trade_plans (
                    created_at, signal_version, planner_version, strategy_mode,
                    balance, leverage, margin_pct, decision,
                    symbol, direction, entry_type, live_price, entry_price,
                    stop_loss, take_profit_1, take_profit_2, margin, qty, max_loss,
                    live_prices_json, result_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    plan_record.get("signal_version"),
                    plan_record.get("planner_version") or "v4",
                    mode,
                    inputs["balance"], inputs["leverage"], inputs["margin_pct"],
                    plan_record.get("decision") or ("trade" if chosen else "no_trade"),
                    chosen.get("symbol"), chosen.get("direction"), chosen.get("entry_type"),
                    chosen.get("live_price"), chosen.get("entry_price"),
                    chosen.get("stop_loss"), chosen.get("take_profit_1"),
                    chosen.get("take_profit_2"), chosen.get("margin"), chosen.get("qty"),
                    chosen.get("max_loss"),
                    _dumps(plan_record.get("live_prices") or {}),
                    _dumps(plan_record),
                ),
            )
            new_plan_id = int(cur.lastrowid)
            plan_record["plan_id"] = new_plan_id
            conn.execute(
                "UPDATE trade_plans SET result_json = ? WHERE id = ?",
                (_dumps(plan_record), new_plan_id),
            )
            cur2 = conn.execute(
                """
                INSERT INTO trades (plan_id, symbol, direction, leverage, status, planned_json,
                    created_at, updated_at, state_json, deviation_json, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_plan_id, symbol, direction, leverage, state["status"],
                    _dumps(planned), now, now, _dumps(state), _dumps(dev), note,
                ),
            )
            trade_id = int(cur2.lastrowid)
            conn.execute(
                "INSERT INTO trade_events (trade_id, seq, type, event_json, created_at) VALUES (?, 1, ?, ?, ?)",
                (trade_id, ev["type"], _dumps(ev), now),
            )
        return self.db.get_trade(trade_id)
