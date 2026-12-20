import re
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.bootstrap import create_app
from database import DatabaseManager
from pipeline.runner import DB_PATH
import storage


def _auth(client):
    import pyotp

    r = client.get("/manage-panel")
    secret = re.search(r'id="secret">([A-Z2-7]+)<', r.text).group(1)
    r = client.post("/api/auth/setup", json={"code": pyotp.TOTP(secret).now()})
    assert r.status_code == 200, r.text


@pytest.fixture
def v4_app():
    app = create_app(include_news=True, mode="v4")
    return app


def _seed_30m(symbol="BTC/USDT", n=600, step=0.0015):
    db = DatabaseManager(DB_PATH)
    now = datetime.now(timezone.utc)
    tf = 30 * 60 * 1000
    end_bucket = (int(now.timestamp() * 1000) // tf) * tf
    start = end_bucket - n * tf
    rows = []
    for i in range(n):
        ts = start + i * tf
        price = 100.0 * (1 + step) ** i
        rows.append([ts, price * 0.999, price * 1.01, price * 0.99, price, 1000.0])
    db.upsert_klines_30m(symbol, rows)
    last = rows[-1]
    return last, db


class FakeFetcher:
    def __init__(self, info):
        self.info = info

    async def fetch(self, symbols, limit=12):
        return {s: self.info for s in symbols}


async def _fake_realtime(symbols):
    return {s: {"success": True, "price": 100.0, "exchange": "fake", "ts": "2026-01-01T00:00:00Z"} for s in symbols}


def _rt_at(price):
    async def _f(symbols):
        return {s: {"success": True, "price": float(price), "exchange": "fake", "ts": "2026-01-01T00:00:00Z"} for s in symbols}
    return _f


class FakeDerivativeService:
    def collect(self, symbol, exchange_name=None):
        return {
            "symbol": symbol,
            "available": True,
            "funding_rate": 0.0001,
            "funding_rate_pct": 0.01,
            "open_interest": 12345.0,
            "open_interest_change_pct": 1.5,
            "crowding_label": "neutral",
            "basis_pct": 0.12,
            "volume_ratio": 2.5,
            "open_interest_change_24h_pct": 6.0,
            "divergence_warnings": ["杠杆推动上涨：现货量能未同步放大，谨慎追多"],
            "errors": [],
            "beta": True,
        }

    def _config(self):
        return {"enable_derivatives": True, "derivatives_veto_enabled": False}


def test_v4_auth_admin_status_and_news(v4_app):
    with TestClient(v4_app, base_url="https://testserver") as client:
        _auth(client)
        cfg = client.get("/api/admin/config").json()
        assert "plan_rules_1h" in cfg and cfg["plan_rules_1h"]["min_adx"] == 20.0
        assert "totp_secret" not in cfg and "session_secret" not in cfg
        r = client.post("/api/admin/config", json={
            "plan_rules_1h": {"min_adx": 18, "min_rr": 1.6},
            "engine_mode": "v4",
        })
        assert r.status_code == 200
        assert storage.get_config_value("plan_rules_1h")["min_adx"] == 18.0
        bad = client.post("/api/admin/config", json={"plan_rules_1h": {"min_sl_dist_pct": 5, "max_sl_dist_pct": 4}})
        assert bad.status_code == 400

        status = client.get("/api/signals/status").json()
        assert "ai_queue" in status
        assert {"pending", "running", "done", "error", "current"} <= set(status["ai_queue"])
        assert status["active_engine"] == "v4"

        news = client.get("/news")
        assert news.status_code == 200
        assert "1H 短线" in news.text
        assert client.get("/news/static/news.js").status_code == 200

    with TestClient(v4_app, base_url="https://testserver") as anon:
        r = anon.get("/news", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/manage-panel?next=/news"


def test_v4_quick_compute_save_trade_and_backtest(v4_app):
    last_bar, db = _seed_30m(n=600)
    storage.update_config({
        "symbols": ["BTC/USDT"],
        "plan_rules_1h": {
            "min_adx": 0, "min_sl_dist_pct": 0.01, "max_sl_dist_pct": 20,
            "min_rr": 0.5, "max_loss_pct": 50, "default_margin_pct": 3,
            "min_margin_pct": 0.1, "stale_minutes": 150,
        },
    })
    container = v4_app.state.container
    container.quick_refresh_service.fetcher = FakeFetcher({
        "success": True, "exchange": "fake", "bars": [last_bar],
    })
    container.quick_refresh_service.realtime_fetcher = _rt_at(last_bar[4])
    container.quick_refresh_service.derivative_service = FakeDerivativeService()

    with TestClient(v4_app, base_url="https://testserver") as client:
        _auth(client)
        resp = client.post("/api/plans/compute", json={
            "balance": 1000, "leverage": 10, "margin_pct": 0, "strategy": "1h",
        })
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["refresh_status"] == "ok"
        doc = data["signal_doc"]
        sig_1h = doc["strategies"]["1h"]["signals"]["BTC/USDT"]
        assert sig_1h["strategy_mode"] == "1h"
        assert sig_1h["derivatives"]["available"] is True
        assert sig_1h["derivatives"]["funding_rate_pct"] == 0.01
        assert sig_1h["derivatives"]["basis_pct"] == 0.12
        assert "杠杆推动上涨：现货量能未同步放大，谨慎追多" in sig_1h["warnings"]
        assert doc["ai_stale"] is True
        assert doc["strategies"]["1h"]["ai_stale"] is True
        plan = data["plan"]
        assert plan["plan_id"] is None
        assert plan["strategy_mode"] == "1h"
        assert plan["source"] == "quick_refresh"
        # compute must not persist trade_plans
        assert db.conn.execute("SELECT COUNT(*) FROM trade_plans").fetchone()[0] == 0
        assert plan["best"] is not None, plan

        # save trade persists system plan + trade atomically
        best = plan["best"]
        trade_payload = {
            "symbol": best["symbol"],
            "direction": "long" if best["direction"] == "bullish" else "short",
            "leverage": 10,
            "note": "test",
            "open": {
                "price": best["entry_price"], "qty": best["qty"],
                "stop_loss": best["stop_loss"], "take_profit_1": best["take_profit_1"],
            },
            "plan": plan,
            "plan_created_at": plan["created_at"],
        }
        r = client.post("/api/trades", json=trade_payload)
        assert r.status_code == 200, r.text
        trade = r.json()
        assert trade["plan_id"]
        plan_row = db.get_trade_plan(trade["plan_id"])
        assert plan_row is not None
        assert plan_row["strategy_mode"] == "1h"
        assert plan_row["created_at"] == plan["created_at"]

        plans = client.get("/api/plans?start_date=2026-01-01&end_date=2030-01-01")
        assert plans.status_code == 200
        assert any(p["id"] == trade["plan_id"] for p in plans.json()["plans"])

        bt = client.post(f"/api/plans/{trade['plan_id']}/backtest", json={})
        assert bt.status_code == 200, bt.text
        assert "result" in bt.json()


def test_v4_quick_refresh_failure_no_plan(v4_app):
    last_bar, db = _seed_30m(n=300)
    storage.set_config_value("symbols", ["BTC/USDT"])
    container = v4_app.state.container

    class FailFetcher:
        async def fetch(self, symbols, limit=12):
            return {s: {"success": False, "bars": [], "error": "down"} for s in symbols}

    container.quick_refresh_service.fetcher = FailFetcher()
    container.quick_refresh_service.realtime_fetcher = _fake_realtime
    with TestClient(v4_app, base_url="https://testserver") as client:
        _auth(client)
        r = client.post("/api/plans/compute", json={"balance": 1000, "leverage": 10, "strategy": "1h"})
        assert r.status_code == 503
        assert "K线刷新失败" in r.json()["detail"]
