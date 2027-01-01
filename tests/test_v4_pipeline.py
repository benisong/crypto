import asyncio
import json
from datetime import datetime, timezone

import storage
from app.adapters.clock import FixedClock, SystemClock
from app.domain.services.coordinator import PipelineCoordinator
from app.domain.services.signal_pipeline_service import SignalPipelineService
from database import DatabaseManager
from pipeline.runner import DB_PATH, LATEST_SIGNAL_FILE
from tests.test_e2e import _seed_30m_bars


class FakeCollector:
    def __init__(self, symbols):
        self.symbols = symbols

    async def collect_all_symbols(self):
        return {
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "results": {
                s: {"symbol": s, "success": True, "mode": "incremental", "exchange": "fake"}
                for s in self.symbols
            },
            "success_count": len(self.symbols),
            "failure_count": 0,
        }


class FakeAIQueue:
    def __init__(self):
        self.enqueued = []

    def enqueue(self, version, jobs):
        self.enqueued.append((version, list(jobs)))

    def summary(self):
        return {"pending": 0, "running": 0, "done": 0, "error": 0, "current": None}


class FakeDerivativeService:
    def collect(self, symbol, exchange_name=None):
        return {"symbol": symbol, "available": False, "errors": ["mock"], "crowding_label": None, "beta": True}

    def _config(self):
        return {}


def test_dual_strategy_pipeline_enqueues_4h_then_1h_and_saves_snapshot(monkeypatch):
    symbols = ["BTC/USDT", "ETH/USDT"]
    storage.set_config_value("symbols", symbols)
    db = DatabaseManager(DB_PATH)
    _seed_30m_bars(db, "BTC/USDT", 20000.0, 0.0004)
    _seed_30m_bars(db, "ETH/USDT", 2000.0, 0.0003)

    async def fake_realtime(syms):
        out = {}
        for s in syms:
            row = db.conn.execute(
                "SELECT close FROM klines_30m WHERE symbol=? ORDER BY open_time DESC LIMIT 1", (s,)
            ).fetchone()
            out[s] = {"success": True, "price": float(row["close"]), "exchange": "fake", "ts": "2026-01-01T00:00:00Z"}
        return out

    async def fake_intel():
        return {"fed_macro": [], "wall_street": [], "crypto_giants": [], "custom": []}

    async def fake_fg():
        return {"today": {"value": 55, "classification": "Greed"}, "yesterday": None}

    coordinator = PipelineCoordinator()
    ai_queue = FakeAIQueue()
    service = SignalPipelineService(
        db, coordinator, ai_queue, FakeDerivativeService(), FixedClock("2026-01-01T04:00:00Z"),
        collector=FakeCollector(symbols),
        realtime_fetcher=fake_realtime,
        intelligence_fetcher=fake_intel,
        fear_greed_fetcher=fake_fg,
        config_provider=lambda key, default=None: storage.get_config_value(key, default),
    )
    ok, why, owner = coordinator.try_start("scheduled")
    assert ok, why
    result = asyncio.run(service.run("scheduled", owner=owner))
    assert coordinator.is_running() is False
    assert set(result["strategies"]) == {"4h", "1h"}
    for mode in ("4h", "1h"):
        assert set(result["strategies"][mode]["signals"]) == set(symbols)
        assert result["strategies"][mode]["ai_status"]["BTC/USDT"] == "pending"
    assert LATEST_SIGNAL_FILE.exists()
    latest = json.loads(LATEST_SIGNAL_FILE.read_text(encoding="utf-8"))
    assert "strategies" in latest and latest["signals"] == latest["strategies"]["4h"]["signals"]
    assert len(ai_queue.enqueued) == 1
    version, jobs = ai_queue.enqueued[0]
    assert version == result["version"]
    modes = [m for m, _ in jobs]
    assert modes == sorted(modes, key=lambda m: 0 if m == "4h" else 1)
    row = db.conn.execute(
        "SELECT result_json FROM signal_snapshots WHERE version = ?", (result["version"],)
    ).fetchone()
    snap = json.loads(row["result_json"])
    assert "strategies" in snap and "1h" in snap["strategies"]


def test_should_enqueue_ai_only_every_4h_scheduled():
    for reason, iso, expected in (
        ("scheduled", "2026-01-01T00:00:00Z", True),
        ("scheduled", "2026-01-01T04:00:00Z", True),
        ("scheduled", "2026-01-01T05:00:00Z", False),
        ("scheduled", "2026-01-01T13:00:00Z", False),
        ("manual", "2026-01-01T08:00:00Z", False),
    ):
        svc = SignalPipelineService(None, None, None, None, FixedClock(iso))
        assert svc._should_enqueue_ai(reason) is expected, (reason, iso)


def test_off_hours_pipeline_skips_ai_enqueue():
    symbols = ["BTC/USDT"]
    storage.set_config_value("symbols", symbols)
    db = DatabaseManager(DB_PATH)
    _seed_30m_bars(db, "BTC/USDT", 20000.0, 0.0004)

    async def fake_realtime(syms):
        out = {}
        for s in syms:
            row = db.conn.execute(
                "SELECT close FROM klines_30m WHERE symbol=? ORDER BY open_time DESC LIMIT 1", (s,)
            ).fetchone()
            out[s] = {"success": True, "price": float(row["close"]), "exchange": "fake", "ts": "2026-01-01T00:00:00Z"}
        return out

    async def fake_intel():
        return {"fed_macro": [], "wall_street": [], "crypto_giants": [], "custom": []}

    async def fake_fg():
        return {"today": {"value": 55, "classification": "Greed"}, "yesterday": None}

    coordinator = PipelineCoordinator()
    ai_queue = FakeAIQueue()
    service = SignalPipelineService(
        db, coordinator, ai_queue, FakeDerivativeService(), FixedClock("2026-01-01T05:00:00Z"),
        collector=FakeCollector(symbols),
        realtime_fetcher=fake_realtime,
        intelligence_fetcher=fake_intel,
        fear_greed_fetcher=fake_fg,
        config_provider=lambda key, default=None: storage.get_config_value(key, default),
    )
    ok, why, owner = coordinator.try_start("scheduled")
    assert ok, why
    result = asyncio.run(service.run("scheduled", owner=owner))
    # 仅用空任务列表作废旧版本任务，不入队新 AI 任务
    assert all(jobs == [] for _, jobs in ai_queue.enqueued)
    assert result["strategies"]["4h"]["ai_status"] == {}
    assert result["strategies"]["1h"]["ai_status"] == {}
