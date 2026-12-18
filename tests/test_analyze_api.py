import asyncio
import time
from datetime import datetime, timezone

import pipeline.ai_cache_manager as ai_cache_manager
import pipeline.collectors as collectors
from database import DatabaseManager
from pipeline.runner import DB_PATH
from tests.test_e2e import _patch_pipeline


def _install_analyze_mocks(monkeypatch, price=36000.0, realtime_ok=True):
    async def fake_realtime(symbols):
        return {
            s: (
                {"success": True, "price": price, "exchange": "fake", "ts": "2026-01-01T00:00:00Z"}
                if realtime_ok
                else {"success": False, "error": "binance/okx down"}
            )
            for s in symbols
        }

    async def fake_intel():
        return {"fed_macro": [], "wall_street": [], "crypto_giants": [], "custom": []}

    async def fake_fg():
        return {"today": {"value": 55, "classification": "Greed"}, "yesterday": None}

    ai_calls = []

    async def fake_briefing(intelligence, fear_greed, signals):
        ai_calls.append(list(signals))
        symbol = next(iter(signals))
        return {
            "enabled": True,
            "macro_and_fed": "macro",
            "market_sentiment_label": "贪婪",
            "coins": {symbol: "点评"},
        }

    monkeypatch.setattr(collectors, "fetch_realtime_tickers", fake_realtime)
    monkeypatch.setattr(collectors, "collect_intelligence", fake_intel)
    monkeypatch.setattr(collectors, "fetch_fear_greed_index", fake_fg)
    monkeypatch.setattr(ai_cache_manager, "generate_briefing", fake_briefing)
    return ai_calls


def test_analyze_aligned_with_pipeline(initialized_client, monkeypatch):
    client, _ = initialized_client
    _patch_pipeline(monkeypatch, symbols=["BTC/USDT"])
    ai_calls = _install_analyze_mocks(monkeypatch)

    resp = client.post("/api/signals/analyze", json={"symbol": "BTC/USDT", "period": "4h"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    signal = data["signal"]
    assert signal["data_source"] == "db"
    assert signal["realtime"]["exchange"] == "fake"
    assert signal["direction_4h"]["direction"] in ("bullish", "bearish", "neutral")
    assert data["ai_analysis"]["coins"] == {"BTC/USDT": "点评"}
    assert len(ai_calls) == 1


def test_analyze_validation_and_realtime_failure(initialized_client, monkeypatch):
    client, _ = initialized_client
    _patch_pipeline(monkeypatch, symbols=["BTC/USDT"])
    ai_calls = _install_analyze_mocks(monkeypatch, realtime_ok=False)

    assert client.post("/api/signals/analyze", json={"symbol": "ETH/USDT", "period": "4h"}).status_code == 400
    assert client.post("/api/signals/analyze", json={"symbol": "BTC/USDT", "period": "bad"}).status_code == 400

    resp = client.post("/api/signals/analyze", json={"symbol": "BTC/USDT", "period": "4h"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["signal"]["status"] == "no_realtime"
    assert data["ai_analysis"] is None
    assert ai_calls == []


def test_analyze_stale_data_returns_error_without_ai(initialized_client, monkeypatch):
    client, _ = initialized_client
    _patch_pipeline(monkeypatch, symbols=["BTC/USDT"])
    ai_calls = _install_analyze_mocks(monkeypatch)
    db = DatabaseManager(DB_PATH)
    with db.transaction() as conn:
        conn.execute(
            "UPDATE klines_30m SET open_time = open_time - ? WHERE symbol = ?",
            (4 * 3600 * 1000, "BTC/USDT"),
        )

    resp = client.post("/api/signals/analyze", json={"symbol": "BTC/USDT", "period": "4h"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["signal"]["status"] == "stale_data"
    assert data["ai_analysis"] is None
    assert ai_calls == []
