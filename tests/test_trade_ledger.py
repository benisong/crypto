import pytest

from pipeline.trade_ledger import LedgerError, apply_events, deviation


def ev(t, **kw):
    return {"type": t, **kw}


def test_long_open_add_partial_close():
    st = apply_events("long", [
        ev("open", price=100, qty=2, stop_loss=97, take_profit_1=106, fee=0.1),
        ev("add", price=103, qty=1),
        ev("move_sl", stop_loss=100),
        ev("reduce", price=106, qty=1.5),
        ev("close", price=104, fee=0.2),
    ])
    assert st["status"] == "closed" and st["qty"] == 0
    assert st["avg_entry"] == pytest.approx(101.0)
    # (106-101)*1.5 + (104-101)*1.5 = 12
    assert st["realized_pnl"] == pytest.approx(12.0)
    assert st["fees"] == pytest.approx(0.3) and st["net_pnl"] == pytest.approx(11.7)
    assert st["avg_exit"] == pytest.approx(105.0)
    assert st["stop_loss"] == 100 and st["first_stop_loss"] == 97 and st["max_qty"] == 3


def test_short_pnl_sign():
    st = apply_events("short", [ev("open", price=2000, qty=1), ev("close", price=1900)])
    assert st["realized_pnl"] == pytest.approx(100.0)


def test_reduce_to_zero_closes():
    st = apply_events("long", [ev("open", price=10, qty=1), ev("reduce", price=9, qty=1)])
    assert st["status"] == "closed" and st["realized_pnl"] == pytest.approx(-1.0)


@pytest.mark.parametrize("events,msg", [
    ([ev("add", price=1, qty=1)], "第一条"),
    ([ev("open", price=1, qty=1), ev("open", price=1, qty=1)], "重复"),
    ([ev("open", price=1, qty=1), ev("reduce", price=1, qty=2)], "超过"),
    ([ev("open", price=1, qty=1), ev("close", price=1), ev("add", price=1, qty=1)], "已平仓"),
    ([ev("open", price=0, qty=1)], "price"),
    ([ev("open", price=1, qty=1), ev("move_sl")], "stop_loss"),
    ([ev("open", price=1, qty=1), ev("bogus")], "未知"),
])
def test_invalid_sequences(events, msg):
    with pytest.raises(LedgerError, match=msg):
        apply_events("long", events)


def test_note_and_fee_allowed_after_close():
    st = apply_events("long", [ev("open", price=10, qty=1), ev("close", price=11),
                               ev("fee", fee=0.05), ev("note", note="复盘：止盈太早")])
    assert st["net_pnl"] == pytest.approx(0.95)


def test_deviation_long():
    planned = {"entry_price": 100, "stop_loss": 97, "qty": 3, "max_loss": 9}
    st = apply_events("long", [ev("open", price=100.5, qty=2, stop_loss=95.5),
                               ev("add", price=101, qty=2), ev("close", price=99)])
    d = deviation("long", planned, st)
    assert d["slippage_pct"] == pytest.approx(0.5)        # 买贵了 0.5%
    assert d["sl_dist_ratio"] == pytest.approx(5 / 3, rel=1e-3)  # 止损放宽
    assert d["qty_ratio"] == pytest.approx(0.667, rel=1e-3)
    assert d["max_qty_ratio"] == pytest.approx(1.333, rel=1e-3)
    # avg 100.75, 卖 99 → -1.75*4 = -7 → -0.778R
    assert d["r_multiple"] == pytest.approx(-7 / 9, rel=1e-3)


def test_deviation_short_slippage_sign():
    st = apply_events("short", [ev("open", price=1990, qty=1)])
    d = deviation("short", {"entry_price": 2000}, st)
    assert d["slippage_pct"] == pytest.approx(0.5)  # 空单卖低了 = 不利
    assert "r_multiple" not in d
