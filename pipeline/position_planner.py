"""
仓位计划（后端版）：根据最新信号 + 下单那一刻的实时价，给出「今天做不做、做哪一单、投多少」。

与旧前端 JS 版相比的修正：
- 止损/止盈是基于上一根已收盘 1H 收盘价算的，这里用实时价重新校验：
  价格已越过止损或已到止盈1 → 信号失效，不做。
- wait_for_pullback=True（1H 超买/超卖或偏离 EMA21 过远）时不给现价单，
  改为在 1H EMA21 挂限价单（仅当 EMA21 落在止损与现价之间）。
- 盈亏比按实际入场价重算，并设最低门槛。
- 所有门槛集中在 DEFAULT_RULES，可被 system_config.json 的 plan_rules 覆盖。

纯函数，不做 IO，方便单测。
"""
from typing import Any, Dict, List, Optional

PLANNER_VERSION = "2026-12-17.1"

DEFAULT_RULES: Dict[str, float] = {
    "min_adx": 25.0,            # 4H ADX 下限
    "min_sl_dist_pct": 2.0,     # 止损距离下限（% of 入场价）
    "max_sl_dist_pct": 4.0,     # 止损距离上限
    "min_rr": 1.5,              # 按实际入场价重算的盈亏比下限
    "max_loss_pct": 5.0,        # 单笔止损亏损占余额上限
    "default_margin_pct": 3.0,  # 未指定单笔占比时的默认保证金占比
    "min_margin_pct": 1.0,      # 被亏损上限压到低于这个占比就不做
    "stale_minutes": 150.0,     # 信号超过这么久视为过期
}


def merge_rules(overrides: Optional[Dict[str, Any]]) -> Dict[str, float]:
    rules = dict(DEFAULT_RULES)
    for k, v in (overrides or {}).items():
        if k in rules:
            try:
                rules[k] = float(v)
            except (TypeError, ValueError):
                pass
    return rules


def _pct(v: float) -> str:
    return f"{v * 100:.2f}%"


def _evaluate_symbol(
    symbol: str,
    sig: Dict[str, Any],
    live_price: Optional[float],
    balance: float,
    leverage: float,
    margin_pct: float,
    rules: Dict[str, float],
) -> Dict[str, Any]:
    """返回 {"ok": True, ...plan} 或 {"ok": False, "symbol", "reasons": [...]}"""

    def skip(*reasons: str) -> Dict[str, Any]:
        return {"ok": False, "symbol": symbol, "reasons": list(reasons)}

    if not sig or sig.get("error"):
        if sig and sig.get("status") == "no_realtime":
            return skip("刷新时实时价拉取失败，暂不给出策略")
        return skip(str((sig or {}).get("error") or "无信号"))

    d4 = sig.get("direction_4h") or {}
    t1 = sig.get("timing_1h") or {}
    rl = sig.get("risk_levels") or {}
    direction = d4.get("direction")
    if direction not in ("bullish", "bearish"):
        return skip("4H 方向不明（震荡），不做")

    if live_price is None or not live_price > 0:
        return skip("下单时实时价拉取失败，不做")

    sl, tp1, tp2 = rl.get("stop_loss"), rl.get("take_profit_1"), rl.get("take_profit_2")
    if sl is None or tp1 is None:
        return skip("信号缺少止损/止盈位")

    long = direction == "bullish"
    P = float(live_price)

    # 1) 实时价是否已越过关键位
    if (long and P <= sl) or (not long and P >= sl):
        return skip(f"实时价 {P:g} 已越过止损 {sl:g}，信号失效")
    if (long and P >= tp1) or (not long and P <= tp1):
        return skip(f"实时价 {P:g} 已到止盈1 {tp1:g}，行情已走完")

    # 2) 入场方式：追单过热时改挂 EMA21 限价
    entry_type, entry = "market", P
    notes: List[str] = []
    if sig.get("wait_for_pullback"):
        ema21 = t1.get("ema21")
        between = ema21 is not None and (
            (long and sl < ema21 < P) or (not long and P < ema21 < sl)
        )
        if not between:
            return skip("1H 过热需等回踩/反弹，但 EMA21 不在止损与现价之间，无合适挂单位")
        entry_type, entry = "limit", float(ema21)
        notes.append(f"1H 过热，不追现价，在 1H EMA21 {entry:g} 挂限价单，未成交就不做")

    # 3) 过滤条件
    reasons: List[str] = []
    adx = d4.get("adx")
    if adx is None or adx < rules["min_adx"]:
        reasons.append(
            f"趋势强度不足（ADX {adx:.1f}）" if adx is not None else "趋势强度不足"
        )
    risk_dist = abs(entry - sl)
    risk_pct = risk_dist / entry
    if risk_pct < rules["min_sl_dist_pct"] / 100:
        reasons.append(f"波动偏低（止损距离 {_pct(risk_pct)}），容易震荡")
    elif risk_pct > rules["max_sl_dist_pct"] / 100:
        reasons.append(f"波动过大（止损距离 {_pct(risk_pct)}）")
    rr = abs(tp1 - entry) / risk_dist
    if rr < rules["min_rr"]:
        reasons.append(f"按当前价重算盈亏比仅 {rr:.2f}（< {rules['min_rr']:g}）")
    if reasons:
        return skip(*reasons)

    # 4) 仓位：保证金 m，亏损 = m * L * risk_pct ≤ max_loss_pct * B
    m_cap = (rules["max_loss_pct"] / 100 * balance) / (leverage * risk_pct)
    want_pct = margin_pct if margin_pct > 0 else rules["default_margin_pct"]
    m = balance * want_pct / 100
    capped = m > m_cap
    if capped:
        m = m_cap
    if m < balance * rules["min_margin_pct"] / 100:
        max_lev = int(rules["max_loss_pct"] / 100 / risk_pct / (rules["min_margin_pct"] / 100))
        return skip(
            f"{leverage:g}x 杠杆下，即使只投 {rules['min_margin_pct']:g}% 也会超过余额 "
            f"{rules['max_loss_pct']:g}% 的亏损上限（建议杠杆 ≤ {max_lev}x）"
        )

    notional = m * leverage
    qty = notional / entry
    loss = qty * risk_dist
    return {
        "ok": True,
        "symbol": symbol,
        "direction": direction,
        "entry_type": entry_type,
        "live_price": P,
        "entry_price": entry,
        "stop_loss": sl,
        "take_profit_1": tp1,
        "take_profit_2": tp2,
        "margin": round(m, 2),
        "notional": round(notional, 2),
        "qty": qty,
        "max_loss": round(loss, 2),
        "loss_pct_of_balance": round(loss / balance * 100, 3),
        "profit_tp1": round(qty * abs(tp1 - entry), 2),
        "profit_tp2": round(qty * abs(tp2 - entry), 2) if tp2 is not None else None,
        "rr": round(rr, 2),
        "sl_dist_pct": round(risk_pct * 100, 3),
        "adx": adx,
        "capped": capped,
        "notes": notes,
    }


def compute_plan(
    signal_doc: Dict[str, Any],
    live_prices: Dict[str, Optional[float]],
    balance: float,
    leverage: float,
    margin_pct: float = 0.0,
    rules: Optional[Dict[str, float]] = None,
    signal_age_minutes: Optional[float] = None,
) -> Dict[str, Any]:
    """
    signal_doc：latest_signal.json 全文
    live_prices：{symbol: 下单时实时价 或 None}
    返回 {decision, best, candidates, skips, warnings, ...}
    """
    rules = rules or dict(DEFAULT_RULES)
    if not (balance > 0 and leverage > 0):
        raise ValueError("余额和杠杆必须大于 0")

    warnings: List[str] = []
    stale = signal_age_minutes is not None and signal_age_minutes > rules["stale_minutes"]
    if stale:
        warnings.append(
            f"信号已生成 {signal_age_minutes / 60:.1f} 小时，已过期，请先刷新再下单"
        )

    plans: List[Dict[str, Any]] = []
    skips: List[Dict[str, Any]] = []
    for symbol in sorted((signal_doc.get("signals") or {}).keys()):
        r = _evaluate_symbol(
            symbol,
            signal_doc["signals"][symbol],
            live_prices.get(symbol),
            balance,
            leverage,
            margin_pct,
            rules,
        )
        (plans if r["ok"] else skips).append(r)

    # 现价单优先于挂单，同类按 ADX 从高到低
    plans.sort(key=lambda p: (p["entry_type"] != "market", -(p["adx"] or 0)))
    best = plans[0] if plans and not stale else None

    return {
        "planner_version": PLANNER_VERSION,
        "signal_version": signal_doc.get("version"),
        "signal_generated_at": signal_doc.get("generated_at"),
        "inputs": {"balance": balance, "leverage": leverage, "margin_pct": margin_pct},
        "rules": rules,
        "decision": "trade" if best else "no_trade",
        "best": best,
        "candidates": plans,
        "skips": skips,
        "warnings": warnings,
    }
