import time
from datetime import datetime, timezone, timedelta

from database import DatabaseManager
from pipeline.freshness import check_kline_freshness, latest_closed_30m_close_time
from pipeline.runner import DB_PATH
from tests.test_e2e import _patch_pipeline


def test_check_kline_freshness_missing_fresh_stale(tmp_path):
    db = DatabaseManager(tmp_path / "f.db")
    try:
        now = datetime.now(timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        ok, reason = check_kline_freshness(db, "BTC/USDT", now_ms)
        assert ok is False and "缺少" in reason

        fresh_open = (now_ms // (30 * 60 * 1000)) * (30 * 60 * 1000) - 30 * 60 * 1000
        db.upsert_klines_30m("BTC/USDT", [[fresh_open, 1, 1, 1, 1, 10]])
        ok, reason = check_kline_freshness(db, "BTC/USDT", now_ms)
        assert ok is True and reason is None
        assert latest_closed_30m_close_time(db, "BTC/USDT") == fresh_open + 30 * 60 * 1000

        stale_open = fresh_open - 4 * 3600 * 1000
        db.upsert_klines_30m("BTC/USDT", [[stale_open, 1, 1, 1, 1, 10]])
        # 最新仍是 fresh_open；用一个更晚的 now 使其过期
        later = now_ms + 4 * 3600 * 1000
        ok, reason = check_kline_freshness(db, "BTC/USDT", later)
        assert ok is False and "过期" in reason
    finally:
        db.close()


def test_refresh_marks_collection_failure_as_stale_data(initialized_client, monkeypatch):
    client, _ = initialized_client
    _patch_pipeline(monkeypatch)
    import pipeline.runner as runner
    from database import DatabaseManager

    symbols = ["BTC/USDT", "ETH/USDT"]
    db = DatabaseManager(DB_PATH)

    class FakeCollector:
        def __init__(self, _db):
            pass

        async def collect_all_symbols(self):
            return {
                "collected_at": datetime.now(timezone.utc).isoformat(),
                "results": {
                    "BTC/USDT": {"symbol": "BTC/USDT", "success": False, "error": "binance/okx down"},
                    "ETH/USDT": {"symbol": "ETH/USDT", "success": True, "exchange": "fake"},
                },
                "success_count": 1,
                "failure_count": 1,
            }

    monkeypatch.setattr(runner, "KlineCollector", FakeCollector)

    resp = client.post("/api/signals/refresh")
    assert resp.status_code == 202
    deadline = time.time() + 30
    while time.time() < deadline:
        status = client.get("/api/signals/status").json()
        if not status["is_running"] and status.get("version", 0) >= 1:
            break
        time.sleep(0.1)
    data = client.get("/api/signals").json()
    assert data["signals"]["BTC/USDT"]["status"] == "stale_data"
    assert "K线采集失败" in data["signals"]["BTC/USDT"]["error"]
    assert "BTC/USDT" not in data.get("ai_analyses", {})
    assert data["signals"]["ETH/USDT"].get("direction_4h") is not None
    assert data["signals"]["ETH/USDT"].get("data_source") == "fake"


def test_refresh_marks_old_cache_as_stale_data(initialized_client, monkeypatch):
    client, _ = initialized_client
    _patch_pipeline(monkeypatch)
    from database import DatabaseManager

    db = DatabaseManager(DB_PATH)
    old_delta = 4 * 3600 * 1000
    with db.transaction() as conn:
        conn.execute(
            "UPDATE klines_30m SET open_time = open_time - ? WHERE symbol = ?",
            (old_delta, "BTC/USDT"),
        )

    resp = client.post("/api/signals/refresh")
    assert resp.status_code == 202
    deadline = time.time() + 30
    while time.time() < deadline:
        status = client.get("/api/signals/status").json()
        if not status["is_running"] and status.get("version", 0) >= 1:
            break
        time.sleep(0.1)
    data = client.get("/api/signals").json()
    assert data["signals"]["BTC/USDT"]["status"] == "stale_data"
    assert "过期" in data["signals"]["BTC/USDT"]["error"]
