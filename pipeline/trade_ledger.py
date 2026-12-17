"""
实盘下单记录：由事件流推导持仓状态与「计划 vs 实际」偏差。

事件类型：
  open      开仓            price, qty 必填；可带 stop_loss/take_profit_1/take_profit_2/fee
  add       加仓            price, qty 必填
  reduce    减仓/部分平仓   price, qty 必填（qty ≤ 当前持仓）
  close     全部平仓        price 必填；qty 省略 = 剩余全部
  move_sl   调整止损        stop_loss 必填
  move_tp   调整止盈        take_profit_1 / take_profit_2 至少一个
  fee       额外费用        fee 必填（资金费等，正数为支出）
  note      备注            note 必填

纯函数，不做 IO。
"""
from typing import Any, Dict, List, Optional

EVENT_TYPES = ("open", "add", "reduce", "close", "move_sl", "move_tp", "fee", "note")
_EPS = 1e-12


class LedgerError(ValueError):
    pass


def _pos(v: Any, name: str) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise LedgerError(f"{name} 必须是数字")
    if not f > 0:
        raise LedgerError(f"{name} 必须大于 0")
    return f


def validate_event(ev: Dict[str, Any], state: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """校验单个事件（state 为应用该事件之前的状态；None 表示还没开仓），返回规范化后的事件"""
    t = ev.get("type")
    if t not in EVENT_TYPES:
        raise LedgerError(f"未知事件类型: {t}")
    out: Dict[str, Any] = {"type": t}
    for k in ("ts", "note"):
        if ev.get(k) not in (None, ""):
            out[k] = str(ev[k])[:500]
    for k in ("stop_loss", "take_profit_1", "take_profit_2"):
        if ev.get(k) not in (None, ""):
            out[k] = _pos(ev[k], k)
    if ev.get("fee") not in (None, ""):
        try:
            out["fee"] = float(ev["fee"])
        except (TypeError, ValueError):
            raise LedgerError("fee 必须是数字")

    if state is None and t != "open":
        raise LedgerError("第一条事件必须是 open")
    if state is not None and t == "open":
        raise LedgerError("已开仓，不能重复 open（加仓请用 add）")
    if state is not None and state["status"] == "closed" and t not in ("note", "fee"):
        raise LedgerError("该单已平仓，只能追加备注或费用")

    if t in ("open", "add", "reduce"):
        out["price"] = _pos(ev.get("price"), "price")
        out["qty"] = _pos(ev.get("qty"), "qty")
    elif t == "close":
        out["price"] = _pos(ev.get("price"), "price")
        if ev.get("qty") not in (None, ""):
            out["qty"] = _pos(ev["qty"], "qty")
    elif t == "move_sl" and "stop_loss" not in out:
        raise LedgerError("move_sl 需要 stop_loss")
    elif t == "move_tp" and "take_profit_1" not in out and "take_profit_2" not in out:
        raise LedgerError("move_tp 需要 take_profit_1 或 take_profit_2")
    elif t == "fee" and "fee" not in out:
        raise LedgerError("fee 事件需要 fee")
    elif t == "note" and "note" not in out:
        raise LedgerError("note 事件需要 note")

    if state is not None and t in ("reduce", "close") and "qty" in out:
        if out["qty"] > state["qty"] * (1 + 1e-9):
            raise LedgerError(f"减仓数量 {out['qty']:g} 超过当前持仓 {state['qty']:g}")
    return out


def apply_events(direction: str, events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """按顺序应用事件，返回持仓状态。direction: long / short"""
    if direction not in ("long", "short"):
        raise LedgerError("direction 必须是 long 或 short")
    sign = 1.0 if direction == "long" else -1.0
    st: Optional[Dict[str, Any]] = None
    for raw in events:
        ev = validate_event(raw, st)
        t = ev["type"]
        if t == "open":
            st = {
                "status": "open", "qty": ev["qty"], "avg_entry": ev["price"],
                "first_entry": ev["price"], "first_qty": ev["qty"], "max_qty": ev["qty"],
                "realized_pnl": 0.0, "fees": 0.0, "exit_qty": 0.0, "exit_value": 0.0,
                "stop_loss": ev.get("stop_loss"), "first_stop_loss": ev.get("stop_loss"),
                "take_profit_1": ev.get("take_profit_1"), "take_profit_2": ev.get("take_profit_2"),
                "opened_at": ev.get("ts"), "closed_at": None, "event_count": 0,
            }
        assert st is not None
        st["event_count"] += 1
        st["fees"] += ev.get("fee", 0.0)
        if t == "add":
            q = st["qty"] + ev["qty"]
            st["avg_entry"] = (st["avg_entry"] * st["qty"] + ev["price"] * ev["qty"]) / q
            st["qty"] = q
            st["max_qty"] = max(st["max_qty"], q)
        elif t in ("reduce", "close"):
            q = ev.get("qty", st["qty"])
            st["realized_pnl"] += sign * (ev["price"] - st["avg_entry"]) * q
            st["exit_qty"] += q
            st["exit_value"] += ev["price"] * q
            st["qty"] -= q
            if t == "close" or st["qty"] <= _EPS * max(1.0, st["max_qty"]):
                st["qty"] = 0.0
                st["status"] = "closed"
                st["closed_at"] = ev.get("ts")
        if t in ("open", "move_sl") and "stop_loss" in ev:
            st["stop_loss"] = ev["stop_loss"]
            if st["first_stop_loss"] is None:
                st["first_stop_loss"] = ev["stop_loss"]
        if t in ("open", "move_tp"):
            for k in ("take_profit_1", "take_profit_2"):
                if k in ev:
                    st[k] = ev[k]
    if st is None:
        raise LedgerError("没有事件")
    st["avg_exit"] = st["exit_value"] / st["exit_qty"] if st["exit_qty"] > 0 else None
    st["net_pnl"] = st["realized_pnl"] - st["fees"]
    return st


def deviation(direction: str, planned: Dict[str, Any], st: Dict[str, Any]) -> Dict[str, Any]:
    """
    计划 vs 实际。planned 字段：entry_price, stop_loss, qty, max_loss（任意可缺）
    - slippage_pct：首笔成交相对计划入场价的不利偏移（正数 = 成交得更差）
    - sl_dist_ratio：首次止损距离 / 计划止损距离（>1 放宽，<1 收紧）
    - qty_ratio：首笔数量 / 计划数量；max_qty_ratio：最大持仓 / 计划数量
    - r_multiple：净盈亏 / 计划最大亏损
    """
    sign = 1.0 if direction == "long" else -1.0
    pe, psl, pq, pml = (planned.get(k) for k in ("entry_price", "stop_loss", "qty", "max_loss"))
    out: Dict[str, Any] = {}
    if pe:
        out["slippage_pct"] = round(sign * (st["first_entry"] - pe) / pe * 100, 4)
    if pe and psl and st.get("first_stop_loss"):
        pd = abs(pe - psl)
        if pd > 0:
            out["sl_dist_ratio"] = round(abs(st["first_entry"] - st["first_stop_loss"]) / pd, 3)
    if pq:
        out["qty_ratio"] = round(st["first_qty"] / pq, 3)
        out["max_qty_ratio"] = round(st["max_qty"] / pq, 3)
    if pml and st["status"] == "closed":
        out["r_multiple"] = round(st["net_pnl"] / pml, 3)
    return out
