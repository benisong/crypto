"""
/api/trades：实盘下单记录（开仓 → 事件 → 平仓）与计划偏差
"""
import pytest

import pipeline.collectors as collectors
from tests.test_plans_api import _fake_tickers, _write_signal


@pytest.fixture
def authed(initialized_client):
    client, _ = initialized_client
    return client


def _plan(client, monkeypatch):
    _write_signal()
    monkeypatch.setattr(collectors, "fetch_realtime_tickers", _fake_tickers(100.0))
    return client.post("/api/plans/compute", json={"balance": 1000, "leverage": 10}).json()


def test_requires_login(client):
    assert client.get("/api/trades").status_code == 401
    body = {"symbol": "X", "direction": "long", "open": {"price": 1, "qty": 1}}
    assert client.post("/api/trades", json=body).status_code == 401
    assert client.post("/api/trades/1/events", json={"type": "note", "note": "x"}).status_code == 401


def test_trade_from_plan_full_lifecycle(authed, monkeypatch):
    plan = _plan(authed, monkeypatch)
    assert plan["best"]["qty"] == pytest.approx(3.0)

    r = authed.post("/api/trades", json={
        "plan_id": plan["plan_id"], "symbol": "BTC/USDT", "direction": "long", "leverage": 10,
        "open": {"price": 100.4, "qty": 2.5, "stop_loss": 96.0, "take_profit_1": 106, "fee": 0.1},
    })
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["status"] == "open" and t["planned"]["entry_price"] == 100.0
    assert t["deviation"]["slippage_pct"] == pytest.approx(0.4)
    assert t["deviation"]["qty_ratio"] == pytest.approx(2.5 / 3, rel=1e-3)
    assert t["deviation"]["sl_dist_ratio"] > 1  # 止损放宽了

    tid = t["id"]
    for ev in ({"type": "move_sl", "stop_loss": 99},
               {"type": "reduce", "price": 105, "qty": 1},
               {"type": "close", "price": 103, "fee": 0.2, "note": "提前走"}):
        r = authed.post(f"/api/trades/{tid}/events", json=ev)
        assert r.status_code == 200, r.text
    t = r.json()
    assert t["status"] == "closed"
    # (105-100.4)*1 + (103-100.4)*1.5 = 4.6 + 3.9 = 8.5; 费用 0.3
    assert t["state"]["net_pnl"] == pytest.approx(8.2)
    assert t["deviation"]["r_multiple"] == pytest.approx(8.2 / 9, rel=1e-3)

    detail = authed.get(f"/api/trades/{tid}").json()
    assert [e["type"] for e in detail["events"]] == ["open", "move_sl", "reduce", "close"]
    assert authed.get("/api/trades?status=closed").json()["trades"][0]["id"] == tid

    # 平仓后不能再加仓，但能补备注
    assert authed.post(f"/api/trades/{tid}/events", json={"type": "add", "price": 1, "qty": 1}).status_code == 400
    assert authed.post(f"/api/trades/{tid}/events", json={"type": "note", "note": "复盘"}).status_code == 200


def test_manual_trade_without_plan(authed):
    r = authed.post("/api/trades", json={"symbol": "ETH/USDT", "direction": "short",
                                         "open": {"price": 2000, "qty": 0.1}})
    assert r.status_code == 200 and r.json()["deviation"] == {}


def test_validation_errors(authed):
    assert authed.post("/api/trades", json={"symbol": "X", "direction": "long",
                                            "open": {"price": -1, "qty": 1}}).status_code == 400
    assert authed.post("/api/trades", json={"symbol": "X", "direction": "up",
                                            "open": {"price": 1, "qty": 1}}).status_code == 400
    assert authed.post("/api/trades", json={"plan_id": 99999, "symbol": "X", "direction": "long",
                                            "open": {"price": 1, "qty": 1}}).status_code == 404
    t = authed.post("/api/trades", json={"symbol": "X", "direction": "long",
                                         "open": {"price": 1, "qty": 1}}).json()
    assert authed.post(f"/api/trades/{t['id']}/events", json={"type": "reduce", "price": 1, "qty": 5}).status_code == 400
    assert authed.post(f"/api/trades/{t['id']}/events", json={"type": "open", "price": 1, "qty": 1}).status_code == 400
    assert authed.post("/api/trades/99999/events", json={"type": "note", "note": "x"}).status_code == 404


def test_trade_plan_symbol_direction_and_field_validation(authed, monkeypatch):
    plan = _plan(authed, monkeypatch)
    # symbol 不在计划中
    r = authed.post(
        "/api/trades",
        json={
            "plan_id": plan["plan_id"],
            "symbol": "DOGE/USDT",
            "direction": "long",
            "open": {"price": 1, "qty": 1},
        },
    )
    assert r.status_code == 400
    # 方向与计划不一致（计划是 bullish -> long）
    r = authed.post(
        "/api/trades",
        json={
            "plan_id": plan["plan_id"],
            "symbol": "BTC/USDT",
            "direction": "short",
            "open": {"price": 100, "qty": 1},
        },
    )
    assert r.status_code == 400
    # leverage / note 范围
    assert authed.post(
        "/api/trades",
        json={"symbol": "btc/usdt", "direction": "long", "leverage": 201,
              "open": {"price": 1, "qty": 1}},
    ).status_code == 400
    assert authed.post(
        "/api/trades",
        json={"symbol": "btc/usdt", "direction": "long", "note": "x" * 501,
              "open": {"price": 1, "qty": 1}},
    ).status_code == 400

    ok = authed.post(
        "/api/trades",
        json={"plan_id": plan["plan_id"], "symbol": " btc/usdt ", "direction": "long",
              "open": {"price": 100, "qty": 1}},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["symbol"] == "BTC/USDT"


def test_plan_result_json_contains_plan_id(authed, monkeypatch):
    plan = _plan(authed, monkeypatch)
    from database import DatabaseManager
    from pipeline.runner import DB_PATH

    row = DatabaseManager(DB_PATH).get_trade_plan(plan["plan_id"])
    import json

    assert json.loads(row["result_json"])["plan_id"] == plan["plan_id"]


def test_trade_event_seq_atomic_under_concurrency(authed):
    t = authed.post(
        "/api/trades",
        json={"symbol": "BTC/USDT", "direction": "long", "open": {"price": 100, "qty": 1}},
    ).json()
    tid = t["id"]
    from database import DatabaseManager
    from pipeline.runner import DB_PATH
    import threading

    db = DatabaseManager(DB_PATH)
    state = t["state"]
    errors = []

    def worker(i):
        try:
            db.append_trade_event(tid, {"type": "note", "note": f"n{i}"}, state, {}, "2026-01-01T00:00:00Z")
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert errors == []
    events = db.get_trade_events(tid)
    seqs = [e["seq"] for e in events]
    assert seqs == list(range(1, len(events) + 1))
