"""
/api/plans/compute：后端仓位试算 + 落库
"""
import json
import sqlite3

import pipeline.collectors as collectors
from pipeline.runner import DB_PATH, LATEST_SIGNAL_FILE, atomic_write_json


def _write_signal(price_close=100.0):
    atomic_write_json(LATEST_SIGNAL_FILE, {
        "version": 42,
        "generated_at": "2099-01-01T00:00:00Z",  # 未来时间 → 不算过期
        "signals": {
            "BTC/USDT": {
                "symbol": "BTC/USDT",
                "direction_4h": {"direction": "bullish", "adx": 30.0},
                "timing_1h": {"close": price_close, "ema21": 99.0},
                "wait_for_pullback": False,
                "risk_levels": {"stop_loss": 97.0, "take_profit_1": 106.0, "take_profit_2": 109.0},
            },
            "SOL/USDT": {"symbol": "SOL/USDT", "status": "no_realtime", "error": "x"},
        },
    })


def _fake_tickers(price):
    async def _f(symbols):
        return {s: {"success": True, "price": price, "exchange": "fake"} for s in symbols}
    return _f


def test_compute_requires_login(client):
    assert client.post("/api/plans/compute", json={"balance": 1000, "leverage": 10}).status_code == 401


def test_compute_persists_plan(initialized_client, monkeypatch):
    client, _ = initialized_client
    _write_signal()
    monkeypatch.setattr(collectors, "fetch_realtime_tickers", _fake_tickers(100.0))

    resp = client.post("/api/plans/compute", json={"balance": 1000, "leverage": 10, "margin_pct": 2})
    assert resp.status_code == 200, resp.text
    plan = resp.json()
    assert plan["decision"] == "trade"
    assert plan["best"]["symbol"] == "BTC/USDT" and plan["best"]["margin"] == 20.0
    assert plan["signal_version"] == 42 and plan["plan_id"]

    con = sqlite3.connect(DB_PATH)
    row = con.execute(
        "SELECT decision, symbol, entry_price, margin, signal_version, result_json FROM trade_plans WHERE id=?",
        (plan["plan_id"],),
    ).fetchone()
    con.close()
    assert row[:5] == ("trade", "BTC/USDT", 100.0, 20.0, 42)
    assert json.loads(row[5])["best"]["qty"] == plan["best"]["qty"]


def test_compute_rejects_when_live_price_crossed_stop(initialized_client, monkeypatch):
    client, _ = initialized_client
    _write_signal()
    monkeypatch.setattr(collectors, "fetch_realtime_tickers", _fake_tickers(96.0))
    plan = client.post("/api/plans/compute", json={"balance": 1000, "leverage": 10}).json()
    assert plan["decision"] == "no_trade" and plan["plan_id"]


def test_compute_validates_input(initialized_client):
    client, _ = initialized_client
    _write_signal()
    assert client.post("/api/plans/compute", json={"balance": 0, "leverage": 10}).status_code == 400
