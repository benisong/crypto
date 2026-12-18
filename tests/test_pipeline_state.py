import asyncio
import json
import time

import pytest

import pipeline.ai_cache_manager as ai_cache_manager
import pipeline.runner as runner
import pipeline.scheduler as scheduler
import storage
from database import DatabaseManager
from pipeline.runner import DB_PATH, LATEST_SIGNAL_FILE


def test_try_start_owner_and_execute_resets(monkeypatch):
    runner.pipeline_state.update({"is_running": False, "current_step": "", "last_error": None, "owner": None})
    started, why = runner.try_start("manual")
    assert started is True and why == ""
    assert runner.pipeline_state["current_step"] == "0/6 准备中"
    owner = runner.pipeline_state["owner"]
    assert owner

    started2, why2 = runner.try_start("manual")
    assert started2 is False and "正在运行" in why2

    async def fake_pipeline(reason):
        return {"version": 1}

    monkeypatch.setattr(runner, "_run_pipeline_async", fake_pipeline)
    monkeypatch.setattr(runner, "_mark_manual_refresh", lambda: None)
    result = runner.execute_pipeline(reason="manual", owner=owner)
    assert result == {"version": 1}
    assert runner.pipeline_state["is_running"] is False
    assert runner.pipeline_state["owner"] is None


def test_maintenance_and_pipeline_mutually_exclusive():
    runner.pipeline_state.update({"is_running": False, "owner": None})
    runner.maintenance_state["running"] = False
    try:
        assert runner.try_acquire_maintenance() is True
        started, why = runner.try_start("manual")
        assert started is False and "维护" in why
        runner.release_maintenance()
        assert runner.try_start("manual")[0] is True
        runner.pipeline_state.update({"is_running": False, "owner": None})
    finally:
        runner.release_maintenance()
        runner.pipeline_state.update({"is_running": False, "owner": None})


def test_version_uses_db_snapshot_max_when_file_missing():
    db = DatabaseManager(DB_PATH)
    result = {
        "version": 7,
        "generated_at": "2026-01-01T00:00:00Z",
        "signals": {},
        "realtime_status": {},
        "ai_analyses": {"BTC/USDT": {"macro_and_fed": "x"}},
        "intelligence": {"fed_macro": []},
        "fear_greed": {"today": {"value": 55, "classification": "Greed"}},
    }
    db.save_signal_snapshot(result, trigger="manual")
    if LATEST_SIGNAL_FILE.exists():
        LATEST_SIGNAL_FILE.unlink()
    assert runner.get_next_version() == 8

    row = db.conn.execute(
        "SELECT result_json FROM signal_snapshots WHERE version = 7"
    ).fetchone()
    full = json.loads(row["result_json"])
    assert full["ai_analyses"]["BTC/USDT"]["macro_and_fed"] == "x"
    assert full["intelligence"] == {"fed_macro": []}
    assert full["fear_greed"]["today"]["value"] == 55


def test_extract_sentiment_prefers_ai_then_fear_greed():
    result = {
        "ai_analyses": {
            "A": {"error": "bad"},
            "B": {"market_sentiment_label": "贪婪"},
        },
        "fear_greed": {"today": {"classification": "Greed"}},
    }
    assert runner._extract_sentiment(result) == "贪婪"
    assert runner._extract_sentiment({"fear_greed": {"today": {"classification": "Neutral"}}}) == "Neutral"
    assert runner._extract_sentiment({}) == ""


def test_history_entry_has_sentiment_and_unique_temp_cleanup(tmp_path):
    if runner.HISTORY_FILE.exists():
        runner.HISTORY_FILE.unlink()
    runner.append_history({"version": 1, "sentiment": "贪婪"})
    lines = runner.HISTORY_FILE.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["sentiment"] == "贪婪"
    leftovers = list(runner.HISTORY_FILE.parent.glob(f".{runner.HISTORY_FILE.name}.*.tmp"))
    assert leftovers == []
    runner.HISTORY_FILE.unlink()


def test_ai_analyze_symbol_never_uses_cache(monkeypatch):
    db = DatabaseManager(DB_PATH)
    manager = ai_cache_manager.AICacheManager(db)
    calls = []

    async def fake_briefing(intelligence, fear_greed, signals):
        calls.append(signals)
        symbol = next(iter(signals))
        return {
            "enabled": True,
            "market_sentiment_label": "贪婪",
            "coins": {symbol: "分析", "OTHER/USDT": "其他"},
        }

    monkeypatch.setattr(ai_cache_manager, "generate_briefing", fake_briefing)
    signal = {"symbol": "BTC/USDT"}
    result1 = asyncio.run(manager.analyze_symbol("BTC/USDT", "4h", {}, {}, signal))
    result2 = asyncio.run(manager.analyze_symbol("BTC/USDT", "4h", {}, {}, signal))
    assert len(calls) == 2
    assert result1["from_cache"] is False and result2["from_cache"] is False
    assert result1["coins"] == {"BTC/USDT": "分析"}


def test_scheduler_morning_report_retries_once(monkeypatch):
    scheduled = []
    monkeypatch.setattr(scheduler, "try_start", lambda reason: (False, "busy"))
    monkeypatch.setattr(
        scheduler,
        "_schedule_retry",
        lambda job_id, func, args=(): scheduled.append((job_id, args)),
    )
    scheduler._scheduled_morning_report(attempt=0)
    assert scheduled == [("morning_report_retry", (1,))]
    scheduler._scheduled_morning_report(attempt=1)
    assert len(scheduled) == 1


def test_scheduler_1d_aggregation_retries_once(monkeypatch):
    scheduled = []
    monkeypatch.setattr(scheduler, "try_acquire_maintenance", lambda: False)
    monkeypatch.setattr(
        scheduler,
        "_schedule_retry",
        lambda job_id, func, args=(): scheduled.append((job_id, args)),
    )
    scheduler._scheduled_1d_aggregation(attempt=0)
    assert scheduled == [("1d_aggregation_retry", (1,))]
    scheduler._scheduled_1d_aggregation(attempt=1)
    assert len(scheduled) == 1


def test_admin_logs_returns_last_50_lines(initialized_client):
    client, _ = initialized_client
    import server
    from logging.handlers import RotatingFileHandler

    assert server.LOG_FILE == storage.DATA_DIR / "app.log"
    root_handlers = [
        h for h in logging_handlers(server) if isinstance(h, RotatingFileHandler)
    ]
    assert root_handlers
    assert root_handlers[0].maxBytes == 5 * 1024 * 1024
    assert root_handlers[0].backupCount == 3

    with open(server.LOG_FILE, "a", encoding="utf-8") as f:
        for i in range(60):
            f.write(f"line-{i}\n")

    resp = client.get("/api/admin/logs")
    assert resp.status_code == 200
    logs = resp.json()["logs"]
    assert len(logs) == 50
    assert logs[-1] == "line-59\n"


def logging_handlers(server_module):
    import logging

    logger = logging.getLogger(server_module.__name__)
    root = logging.getLogger()
    return list(root.handlers) + list(logger.handlers)
