from datetime import datetime, timedelta, timezone

from database import DatabaseManager
from pipeline.runner import DB_PATH


def test_periods_validation_and_no_data(initialized_client):
    client, _ = initialized_client
    assert client.get("/api/signals/periods?symbol=BTC/USDT&period=bad").status_code == 400
    assert client.get("/api/signals/periods?symbol=%20&period=1h").status_code == 400

    resp = client.get("/api/signals/periods?symbol=BTC/USDT&period=30d")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ohlcv"] == []
    assert data["data_status"] == "no_data"
    assert data["bars_count"] == 0
    assert data["warning"]


def test_periods_partial_and_ma20_warning(initialized_client):
    client, _ = initialized_client
    db = DatabaseManager(DB_PATH)
    now = datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    rows = []
    for i in range(10):
        ts = now_ms - (i + 1) * 86400000
        rows.append([ts, 1, 2, 0.5, 1.5, 10])
    db.upsert_klines_1d("BTC/USDT", rows)

    resp = client.get("/api/signals/periods?symbol=BTC/USDT&period=1d")
    assert resp.status_code == 200
    data = resp.json()
    assert data["bars_count"] == 10
    assert data["data_status"] == "partial"
    assert "MA20" in data["warning"]
    assert data["indicators"]["ma20"] is None


def test_periods_fallback_from_30m_when_1d_empty(initialized_client):
    client, _ = initialized_client
    db = DatabaseManager(DB_PATH)
    now = datetime.now(timezone.utc)
    end_ms = int(now.timestamp() * 1000)
    start_day = (end_ms // 86400000) * 86400000 - 2 * 86400000
    rows = []
    for day in range(2):
        for i in range(48):
            ts = start_day + day * 86400000 + i * 1800000
            rows.append([ts, 1, 2, 0.5, 1.5, 10])
    db.upsert_klines_30m("BTC/USDT", rows)

    resp = client.get("/api/signals/periods?symbol=BTC/USDT&period=1d")
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "30m_derived"
    assert data["data_status"] == "partial"
    assert data["bars_count"] == 2
    assert data["warning"]


def test_morning_report_not_found_and_invalid_date(initialized_client):
    client, _ = initialized_client
    assert client.get("/api/morning-report?date=2026-13-99").status_code == 400
    assert client.get("/api/morning-report?date=2099-01-01").status_code == 404

    db = DatabaseManager(DB_PATH)
    db.set_morning_report("2026-01-02", {"report_date": "2026-01-02", "ok": True})
    resp = client.get("/api/morning-report?date=2026-01-02")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
