"""下单记录自动试算 / 自动平仓测试。"""
from datetime import datetime, timezone

from app.domain.services.trade_monitor_service import TradeMonitorService, simulate_exit
from database import DatabaseManager
from pipeline.trade_ledger import apply_events, deviation, validate_event

BASE_MS = int(datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _bar(open_ms, high, low):
    return {"open_time": open_ms, "open": (high + low) / 2, "high": high, "low": low, "close": (high + low) / 2}


def _make_trade(db, symbol="BTC/USDT", direction="long", price=100.0, sl=95.0, tp1=110.0):
    now = "2026-12-21T00:00:00Z"
    ev = validate_event(
        {"type": "open", "price": price, "qty": 1, "stop_loss": sl, "take_profit_1": tp1, "ts": now},
        None,
    )
    state = apply_events(direction, [ev])
    return db.create_trade(None, symbol, direction, 10, None, {}, ev, state, deviation(direction, {}, state), now)


def _insert_bar(db, symbol, bar):
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO klines_30m
                (symbol, open_time, open, high, low, close, volume, close_time, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                symbol,
                bar["open_time"],
                bar["open"],
                bar["high"],
                bar["low"],
                bar["close"],
                0.0,
                bar["open_time"] + 30 * 60 * 1000,
                "2026-12-21T00:00:00Z",
            ),
        )


def test_simulate_exit_tp1_sl_uncertain_open():
    bar = _bar(1800000, 112.0, 99.0)  # 00:30 UTC
    r = simulate_exit("long", 100.0, 95.0, 110.0, [bar])
    assert r["status"] == "tp1" and r["exit_price"] == 110.0 and r["r_multiple"] == 2.0
    r = simulate_exit("long", 100.0, 95.0, 110.0, [_bar(1800000, 100.0, 94.0)])
    assert r["status"] == "sl" and r["exit_price"] == 95.0 and r["r_multiple"] == -1.0
    r = simulate_exit("long", 100.0, 95.0, 110.0, [_bar(1800000, 112.0, 94.0)])
    assert r["status"] == "uncertain" and r["exit_price"] is None
    r = simulate_exit("long", 100.0, 95.0, 110.0, [_bar(1800000, 105.0, 98.0)])
    assert r["status"] == "open"
    # 做空方向
    r = simulate_exit("short", 100.0, 105.0, 90.0, [_bar(1800000, 100.0, 89.0)])
    assert r["status"] == "tp1" and r["exit_price"] == 90.0


def test_auto_close_tp1_writes_close_event(tmp_path):
    db = DatabaseManager(tmp_path / "t1.db")
    tid = _make_trade(db)
    _insert_bar(db, "BTC/USDT", _bar(BASE_MS + 1800000, 111.0, 99.0))  # 00:30 那根触及 110
    out = TradeMonitorService(db).check_open_trades()
    assert out["auto_closed"] == 1
    trade = db.get_trade(tid)
    assert trade["status"] == "closed"
    assert trade["auto_closed"] == 1 and trade["sim_status"] == "tp1"
    assert trade["sim_r"] == 2.0
    events = db.get_trade_events(tid)
    assert events[-1]["type"] == "close" and events[-1]["price"] == 110.0
    assert "自动平仓" in events[-1]["note"]
    # 已平仓不再重复试算
    out2 = TradeMonitorService(db).check_open_trades()
    assert out2["checked"] == 0


def test_auto_close_sl(tmp_path):
    db = DatabaseManager(tmp_path / "t2.db")
    tid = _make_trade(db)
    _insert_bar(db, "BTC/USDT", _bar(BASE_MS + 1800000, 101.0, 94.0))
    TradeMonitorService(db).check_open_trades()
    trade = db.get_trade(tid)
    assert trade["status"] == "closed" and trade["sim_status"] == "sl"
    assert trade["sim_r"] == -1.0 and trade["auto_closed"] == 1


def test_uncertain_not_auto_closed(tmp_path):
    db = DatabaseManager(tmp_path / "t3.db")
    tid = _make_trade(db)
    _insert_bar(db, "BTC/USDT", _bar(BASE_MS + 1800000, 112.0, 94.0))
    out = TradeMonitorService(db).check_open_trades()
    assert out["uncertain"] == 1 and out["auto_closed"] == 0
    trade = db.get_trade(tid)
    assert trade["status"] == "open" and trade["sim_status"] == "uncertain"
    assert len(db.get_trade_events(tid)) == 1


def test_open_keeps_position(tmp_path):
    db = DatabaseManager(tmp_path / "t4.db")
    tid = _make_trade(db)
    _insert_bar(db, "BTC/USDT", _bar(BASE_MS + 1800000, 105.0, 98.0))
    TradeMonitorService(db).check_open_trades()
    trade = db.get_trade(tid)
    assert trade["status"] == "open" and trade["sim_status"] == "open"


def test_manual_closed_trade_skipped(tmp_path):
    db = DatabaseManager(tmp_path / "t5.db")
    tid = _make_trade(db)
    _insert_bar(db, "BTC/USDT", _bar(BASE_MS + 1800000, 111.0, 99.0))
    # 用户已经手动平仓
    events = db.get_trade_events(tid)
    history = [{k: v for k, v in e.items() if k not in ("seq", "recorded_at")} for e in events]
    prev = apply_events("long", history)
    close_ev = validate_event({"type": "close", "price": 101.0, "ts": "2026-12-21T00:20:00Z"}, prev)
    state = apply_events("long", history + [close_ev])
    db.append_trade_event(tid, close_ev, state, deviation("long", {}, state), "2026-12-21T00:20:00Z")
    out = TradeMonitorService(db).check_open_trades()
    assert out["checked"] == 0
    trade = db.get_trade(tid)
    assert trade["status"] == "closed" and not trade["auto_closed"]
    assert len(db.get_trade_events(tid)) == 2
