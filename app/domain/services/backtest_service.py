"""Single-plan 30m backtest service (system plan baseline, 30 minute cache)."""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.domain.models import BacktestResult, BacktestScenario

TF_MS = 30 * 60 * 1000
UTC8 = timezone(timedelta(hours=8))


def _parse_iso_ms(value: str) -> int:
    return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)


class BacktestService:
    def __init__(self, db, repository, clock):
        self.db = db
        self.repository = repository
        self.clock = clock

    # ---------- plan queries ----------
    def list_saved_plans(self, start_date: str, end_date: str) -> List[Dict[str, Any]]:
        start_local = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=UTC8)
        end_local = datetime.strptime(end_date, "%Y-%m-%d").replace(tzinfo=UTC8) + timedelta(days=1)
        start_iso = start_local.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        end_iso = end_local.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        rows = self.repository.list_saved_plans(start_iso, end_iso)
        out = []
        for item in rows:
            result = item.pop("result", {})
            item.pop("plan_symbol", None)
            item.pop("trade_symbol", None)
            item["plan"] = result
            out.append(item)
        return out

    # ---------- backtest ----------
    def _select_candidate(self, row: Dict[str, Any], result: Dict[str, Any], symbol: Optional[str]):
        candidates = [result.get("best")] + list(result.get("candidates") or [])
        if symbol:
            for c in candidates:
                if c and c.get("symbol") == symbol:
                    return c
            # fall back to row fields if row symbol matches
            if row.get("symbol") == symbol and row.get("entry_price") is not None:
                return {
                    "symbol": symbol,
                    "direction": row.get("direction"),
                    "entry_type": row.get("entry_type") or "market",
                    "entry_price": row.get("entry_price"),
                    "stop_loss": row.get("stop_loss"),
                    "take_profit_1": row.get("take_profit_1"),
                    "take_profit_2": row.get("take_profit_2"),
                    "qty": row.get("qty"),
                    "max_loss": row.get("max_loss"),
                }
            raise ValueError(f"计划 #{row['id']} 中不包含币种 {symbol}")
        if result.get("best"):
            return result["best"]
        return {
            "symbol": row.get("symbol"),
            "direction": row.get("direction"),
            "entry_type": row.get("entry_type") or "market",
            "entry_price": row.get("entry_price"),
            "stop_loss": row.get("stop_loss"),
            "take_profit_1": row.get("take_profit_1"),
            "take_profit_2": row.get("take_profit_2"),
            "qty": row.get("qty"),
            "max_loss": row.get("max_loss"),
        }

    def backtest(self, plan_id: int, symbol: Optional[str] = None) -> Dict[str, Any]:
        now_iso = self.clock.now_iso()
        now_ms = self.clock.now_ms()
        stored = self.repository.get_plan(plan_id)
        if not stored:
            raise KeyError(f"计划 #{plan_id} 不存在")
        row = stored["row"]
        result_json = stored["result"]
        candidate = self._select_candidate(row, result_json, symbol)
        chosen_symbol = candidate.get("symbol") or row.get("symbol")
        cache_key = f"{plan_id}:{chosen_symbol}"
        cached = self.repository.get_cached(cache_key, now_iso)
        if cached:
            payload = dict(cached["result"])
            payload["cached"] = True
            return {"cached": True, "expires_at": cached["expires_at"], "result": payload}

        plan_created_at = row.get("created_at") or result_json.get("created_at")
        plan_ms = _parse_iso_ms(plan_created_at)
        if plan_ms < now_ms - 90 * 86400000:
            return {
                "cached": False,
                "result": BacktestResult(
                    plan_id=plan_id,
                    symbol=chosen_symbol,
                    strategy_mode=row.get("strategy_mode") or "4h",
                    direction=candidate.get("direction") or "",
                    entry_type=candidate.get("entry_type") or "market",
                    status="insufficient_history",
                    filled=False,
                    message="K 线历史不足（超过 90 天），无法回测",
                ).to_dict(),
            }
        scan_start = ((plan_ms // TF_MS) + 1) * TF_MS

        # 数据是否已覆盖到当前应有的最新已收盘 30m K 线
        kline_row = self.db.conn.execute(
            "SELECT MAX(open_time) AS t FROM klines_30m WHERE symbol = ?",
            (chosen_symbol,),
        ).fetchone()
        latest_open = int(kline_row["t"]) if kline_row and kline_row["t"] is not None else None
        latest_close = latest_open + TF_MS if latest_open is not None else None
        expected_close = (now_ms // TF_MS) * TF_MS
        if latest_close is None or latest_close < expected_close:
            return {
                "cached": False,
                "result": BacktestResult(
                    plan_id=plan_id,
                    symbol=chosen_symbol,
                    strategy_mode=row.get("strategy_mode") or "4h",
                    direction=candidate.get("direction") or "",
                    entry_type=candidate.get("entry_type") or "market",
                    status="data_not_ready",
                    filled=False,
                    message="K 线尚未更新，请等待下一次整点更新后再回测",
                ).to_dict(),
            }

        rows = self.db.conn.execute(
            """
            SELECT open_time, open, high, low, close, volume FROM klines_30m
            WHERE symbol = ? AND open_time >= ? AND open_time <= ?
            ORDER BY open_time ASC
            """,
            (chosen_symbol, scan_start, now_ms),
        ).fetchall()
        bars = [dict(r) for r in rows]

        model = self._simulate(plan_id, row, candidate, plan_ms, bars, now_ms)
        payload = model.to_dict()
        expires_iso = (self.clock.now_utc() + timedelta(minutes=30)).isoformat().replace("+00:00", "Z") if hasattr(self.clock, "now_utc") else now_iso
        if model.status != "data_not_ready":
            try:
                self.repository.set_cache(cache_key, payload, now_iso, expires_iso)
            except Exception:
                pass
        return {"cached": False, "expires_at": expires_iso, "result": payload}

    def _simulate(
        self,
        plan_id: int,
        row: Dict[str, Any],
        candidate: Dict[str, Any],
        plan_ms: int,
        bars: List[Dict[str, Any]],
        now_ms: int,
    ) -> BacktestResult:
        symbol = candidate.get("symbol") or row.get("symbol")
        direction = candidate.get("direction") or row.get("direction")
        is_long = direction in ("bullish", "long")
        entry_type = candidate.get("entry_type") or "market"
        entry_price = candidate.get("entry_price") or row.get("entry_price")
        stop_loss = candidate.get("stop_loss") or row.get("stop_loss")
        take_profit_1 = candidate.get("take_profit_1") or row.get("take_profit_1")
        qty = candidate.get("qty") or row.get("qty")
        mode = row.get("strategy_mode") or "4h"

        base = BacktestResult(
            plan_id=plan_id,
            symbol=symbol,
            strategy_mode=mode,
            direction=direction or "",
            entry_type=entry_type,
            status="unfilled",
            entry_price=entry_price,
        )
        if entry_price is None or stop_loss is None or take_profit_1 is None:
            base.status = "error"
            base.message = "计划缺少入场/止损/止盈位"
            return base

        risk_dist = abs(entry_price - stop_loss)
        reward_dist = abs(take_profit_1 - entry_price)
        tp_r = round(reward_dist / risk_dist, 3) if risk_dist > 0 else None

        fill_idx: Optional[int] = None
        fill_elapsed: Optional[float] = None
        if entry_type == "market":
            fill_idx = 0
            fill_elapsed = 0.0
        else:
            for i, bar in enumerate(bars):
                if is_long and float(bar["low"]) <= entry_price:
                    fill_idx = i
                    fill_elapsed = max(0.0, (int(bar["open_time"]) - plan_ms) / 60000.0)
                    break
                if not is_long and float(bar["high"]) >= entry_price:
                    fill_idx = i
                    fill_elapsed = max(0.0, (int(bar["open_time"]) - plan_ms) / 60000.0)
                    break
        if fill_idx is None:
            base.status = "unfilled"
            base.fill_elapsed_minutes = round((now_ms - plan_ms) / 60000.0, 1)
            base.message = "至今未触发入场价"
            return base

        base.filled = True
        base.fill_elapsed_minutes = round(fill_elapsed or 0.0, 1)

        exit_idx = len(bars) - 1
        status = "open"
        exit_price = None
        exit_elapsed = None
        scenarios: List[BacktestScenario] = []

        for i in range(fill_idx, len(bars)):
            bar = bars[i]
            high = float(bar["high"])
            low = float(bar["low"])
            hit_sl = (low <= stop_loss) if is_long else (high >= stop_loss)
            hit_tp = (high >= take_profit_1) if is_long else (low <= take_profit_1)
            if hit_sl and hit_tp:
                status = "uncertain"
                exit_idx = i
                exit_elapsed = max(0.0, (int(bar["open_time"]) - plan_ms) / 60000.0)
                scenarios = [
                    BacktestScenario(outcome="sl", exit_price=stop_loss, r_multiple=-1.0),
                    BacktestScenario(outcome="tp1", exit_price=take_profit_1, r_multiple=tp_r),
                ]
                break
            if hit_sl:
                status = "sl"
                exit_idx = i
                exit_price = stop_loss
                exit_elapsed = max(0.0, (int(bar["open_time"]) - plan_ms) / 60000.0)
                break
            if hit_tp:
                status = "tp1"
                exit_idx = i
                exit_price = take_profit_1
                exit_elapsed = max(0.0, (int(bar["open_time"]) - plan_ms) / 60000.0)
                break

        # MAE over fill..exit (or latest closed bar if still open)
        period = bars[fill_idx: exit_idx + 1] if fill_idx <= exit_idx else bars[fill_idx:]
        if period:
            extreme = min(float(b["low"]) for b in period) if is_long else max(float(b["high"]) for b in period)
            adverse = max(0.0, (entry_price - extreme) / entry_price * 100 if is_long else (extreme - entry_price) / entry_price * 100)
            base.mae_pct = round(adverse, 3)
            if qty:
                base.mae_amount = round(adverse / 100 * entry_price * float(qty), 4)
            if risk_dist > 0:
                base.mae_r = round((abs(entry_price - extreme) / risk_dist), 3)

        base.status = status
        base.exit_price = exit_price
        base.exit_elapsed_minutes = round(exit_elapsed, 1) if exit_elapsed is not None else None
        base.scenarios = scenarios
        if status == "tp1":
            base.r_multiple = tp_r
        elif status == "sl":
            base.r_multiple = -1.0
        elif status == "uncertain":
            base.r_multiple = None
        else:
            base.r_multiple = None
        return base
