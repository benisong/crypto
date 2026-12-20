from datetime import datetime, timedelta, timezone

import pytest

from app.adapters.clock import FixedClock
from app.adapters.repositories import SqliteAIJobRepository, SqliteBacktestRepository
from app.domain.models import DerivativeSnapshot
from app.domain.services.ai_queue_service import AIQueueService
from app.domain.services.backtest_service import BacktestService
from app.domain.services.derivatives_service import DerivativeService
from app.domain.strategies.short_1h import Short1HStrategy
from database import DatabaseManager


def _bars(base, step, n, tf):
    ts = 1_700_000_000_000
    out = []
    for i in range(n):
        p = base * (1 + step) ** i
        out.append([ts + i * tf, p * 0.999, p * 1.002, p * 0.998, p, 1000.0])
    return out


class FakeAgg:
    def __init__(self, bars_1h):
        self.bars_1h = bars_1h

    def get_multi_period_ohlcv(self, symbol, period, bars=120):
        return self.bars_1h[-bars:] if period == "1h" else []


def test_short_1h_bullish_and_bearish():
    strat = Short1HStrategy(FakeAgg(_bars(2000, 0.003, 120, 3600_000)))
    sig = strat.generate_signal("ETH/USDT", 1.5, 3.0)
    assert sig["strategy_mode"] == "1h"
    assert sig["direction"]["direction"] == "bullish"
    assert sig["risk_levels"]["stop_loss"] < sig["timing_1h"]["close"]
    assert sig["risk_levels"]["take_profit_1"] > sig["timing_1h"]["close"]

    strat2 = Short1HStrategy(FakeAgg(_bars(2000, -0.003, 120, 3600_000)))
    sig2 = strat2.generate_signal("ETH/USDT", 1.5, 3.0)
    assert sig2["direction"]["direction"] == "bearish"
    assert sig2["risk_levels"]["stop_loss"] > sig2["timing_1h"]["close"]


def test_short_1h_insufficient_data():
    sig = Short1HStrategy(FakeAgg(_bars(2000, 0.003, 30, 3600_000))).generate_signal("ETH/USDT", 1.5, 3.0)
    assert "error" in sig


def test_derivative_service_partial_and_crowding():
    class Repo:
        def __init__(self):
            self.saved = []
        def latest_open_interest(self, symbol, exchange=None):
            return 100.0
        def save(self, snap):
            self.saved.append(snap)

    class Provider:
        def __init__(self, snap):
            self.snap = snap
        def fetch(self, symbol, exchange_name=None):
            return self.snap

    snap = DerivativeSnapshot(
        symbol="BTC/USDT", exchange="binance", ts="2026-01-01T00:00:00Z",
        funding_rate=-0.001, funding_rate_pct=-0.1, open_interest=110.0,
        available=True, errors=["long_short_ratio: unsupported"],
    )
    repo = Repo()
    svc = DerivativeService(Provider(snap), repo, config_provider=lambda: {})
    data = svc.collect("BTC/USDT", "binance")
    assert data["available"] is True
    assert data["open_interest_change_pct"] == pytest.approx(10.0)
    assert data["crowding_label"] == "short_crowded"

    unavailable = DerivativeSnapshot(symbol="ETH/USDT", available=False, errors=["down"])
    svc2 = DerivativeService(Provider(unavailable), Repo(), config_provider=lambda: {})
    data2 = svc2.collect("ETH/USDT")
    assert data2["available"] is False
    assert data2["crowding_label"] is None


def test_derivative_divergence_warnings_and_disable():
    class Repo:
        def latest_open_interest(self, symbol, exchange=None):
            return None

        def save(self, snap):
            pass

    class Provider:
        def __init__(self, snap):
            self.snap = snap

        def fetch(self, symbol, exchange_name=None):
            return self.snap

    def run(snap, cfg=None):
        svc = DerivativeService(Provider(snap), Repo(), config_provider=lambda: cfg or {})
        return svc.collect("BTC/USDT", "binance")

    base = dict(
        symbol="BTC/USDT", exchange="binance", ts="2026-01-01T00:00:00Z",
        available=True, funding_rate=0.0001, funding_rate_pct=0.01,
        open_interest=100.0,
    )

    leverage = run(DerivativeSnapshot(
        **base, perp_change_24h_pct=5.0, open_interest_change_24h_pct=12.0,
        volume_ratio=6.0, basis_pct=0.1,
    ))
    assert any("杠杆推动上涨" in w for w in leverage["divergence_warnings"])

    short_cover = run(DerivativeSnapshot(
        **base, perp_change_24h_pct=5.0, open_interest_change_24h_pct=-12.0,
    ))
    assert any("空头回补" in w for w in short_cover["divergence_warnings"])

    new_short = run(DerivativeSnapshot(
        **base, perp_change_24h_pct=-5.0, open_interest_change_24h_pct=12.0,
    ))
    assert any("新增空头" in w for w in new_short["divergence_warnings"])

    unwind = run(DerivativeSnapshot(
        **base, perp_change_24h_pct=-5.0, open_interest_change_24h_pct=-12.0,
    ))
    assert any("多头去杠杆" in w for w in unwind["divergence_warnings"])

    basis = run(DerivativeSnapshot(**base, basis_pct=0.8))
    assert any("永续溢价极端" in w for w in basis["divergence_warnings"])

    disabled = run(DerivativeSnapshot(**base, basis_pct=0.8), {"divergence_enabled": False})
    assert disabled["divergence_warnings"] == []

    missing = run(DerivativeSnapshot(**base, perp_change_24h_pct=5.0))
    assert missing["divergence_warnings"] == []


def test_apply_derivatives_appends_divergence_warnings_without_veto():
    from app.domain.services.derivatives_service import apply_derivatives_to_signal

    sig = {"direction": {"direction": "bullish"}}
    data = {
        "available": True,
        "crowding_label": "neutral",
        "divergence_warnings": ["杠杆推动上涨：现货量能未同步放大，谨慎追多"],
    }
    out = apply_derivatives_to_signal(sig, data, {"derivatives_veto_enabled": True})
    assert out["derivatives"] is data
    assert "杠杆推动上涨：现货量能未同步放大，谨慎追多" in out["warnings"]
    assert "derivatives_veto" not in out


def _insert_plan(db, created_at, symbol="BTC/USDT", direction="bullish", entry_type="market",
                 entry=100.0, sl=97.0, tp1=106.0, strategy_mode="4h", with_trade=True):
    plan = {
        "created_at": created_at,
        "signal_version": 1,
        "planner_version": "test",
        "strategy_mode": strategy_mode,
        "inputs": {"balance": 1000, "leverage": 10, "margin_pct": 0},
        "decision": "trade",
        "best": {
            "symbol": symbol, "direction": direction, "entry_type": entry_type,
            "entry_price": entry, "stop_loss": sl, "take_profit_1": tp1,
            "take_profit_2": None, "qty": 1.0, "margin": 100.0, "max_loss": 3.0,
            "live_price": entry,
        },
        "candidates": [],
    }
    plan_id = db.insert_trade_plan(plan, {symbol: entry})
    if with_trade:
        db.create_trade(plan_id, symbol, "long" if direction == "bullish" else "short", 10, None,
                        {}, {"type": "open", "price": entry, "qty": 1.0}, {"status": "open"},
                        {}, created_at)
    return plan_id


def test_backtest_market_tp1_mae_and_cache(tmp_path):
    db = DatabaseManager(tmp_path / "bt.db")
    try:
        clock = FixedClock("2026-01-02T00:00:00Z")
        repo = SqliteBacktestRepository(db)
        svc = BacktestService(db, repo, clock)
        created = "2026-01-01T00:00:00Z"
        plan_id = _insert_plan(db, created, entry=100, sl=90, tp1=106)
        base = int(datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp() * 1000)
        tf = 30 * 60 * 1000
        # last closed bar must match expected_close = floor(now/30m)*30m
        now_ms = clock.now_ms()
        # create bars starting after plan: scan_start = 01-01 00:30
        bars = []
        for i in range(3):
            ts = base + (i + 1) * tf
            # bar1: low 94 => MAE 6%; bar2: high 107 => TP1
            high = 107 if i == 1 else 101
            low = 94 if i == 0 else 99
            bars.append([ts, 100, high, low, 100, 10])
        # fill up to expected close with dummy bars to satisfy readiness
        # easiest: make clock now such that expected_close == last bar close
        last_close = bars[-1][0] + tf
        clock = FixedClock(datetime.fromtimestamp(last_close / 1000, tz=timezone.utc).isoformat())
        svc = BacktestService(db, repo, clock)
        db.upsert_klines_30m("BTC/USDT", bars)
        res = svc.backtest(plan_id)
        r = res["result"]
        assert r["status"] == "tp1" and r["filled"] is True
        assert r["fill_elapsed_minutes"] == 0.0
        assert r["r_multiple"] == pytest.approx(0.6)
        assert r["mae_pct"] == pytest.approx(6.0)
        assert r["mae_amount"] == pytest.approx(6.0)
        # cache hit
        res2 = svc.backtest(plan_id)
        assert res2["cached"] is True
        assert res2["result"]["status"] == "tp1"
        # list saved plans UTC+8 date
        plans = svc.list_saved_plans("2026-01-01", "2026-01-01")
        assert any(p["id"] == plan_id for p in plans)
    finally:
        db.close()


def test_backtest_limit_unfilled_and_same_bar_uncertain(tmp_path):
    db = DatabaseManager(tmp_path / "bt2.db")
    try:
        tf = 30 * 60 * 1000
        created = "2026-01-01T00:00:00Z"
        base = int(datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp() * 1000)
        # limit entry at 99, never touched
        plan_id = _insert_plan(db, created, entry_type="limit", entry=99, sl=97, tp1=106)
        bars = [[base + (i + 1) * tf, 100, 101, 100, 100, 10] for i in range(3)]
        last_close = bars[-1][0] + tf
        clock = FixedClock(datetime.fromtimestamp(last_close / 1000, tz=timezone.utc).isoformat())
        svc = BacktestService(db, SqliteBacktestRepository(db), clock)
        db.upsert_klines_30m("BTC/USDT", bars)
        res = svc.backtest(plan_id)["result"]
        assert res["status"] == "unfilled" and res["filled"] is False

        # same bar touches both SL and TP1
        plan_id2 = _insert_plan(db, created, entry_type="market", entry=100, sl=97, tp1=106)
        bars2 = [[base + (i + 1) * tf, 100, 100, 100, 100, 10] for i in range(2)]
        bars2[0] = [base + tf, 100, 107, 96, 100, 10]
        db.upsert_klines_30m("BTC/USDT", bars2)
        res2 = svc.backtest(plan_id2)["result"]
        assert res2["status"] == "uncertain"
        assert {s["outcome"] for s in res2["scenarios"]} == {"sl", "tp1"}
    finally:
        db.close()


def test_backtest_data_not_ready(tmp_path):
    db = DatabaseManager(tmp_path / "bt3.db")
    try:
        plan_id = _insert_plan(db, "2026-01-01T00:00:00Z", entry_type="market")
        clock = FixedClock("2026-01-05T00:00:00Z")
        svc = BacktestService(db, SqliteBacktestRepository(db), clock)
        res = svc.backtest(plan_id)
        assert res["result"]["status"] == "data_not_ready"
    finally:
        db.close()


def test_ai_queue_order_supersede_and_restart(tmp_path):
    db = DatabaseManager(tmp_path / "ai.db")
    try:
        repo = SqliteAIJobRepository(db)
        processed = []

        class Provider:
            async def analyze_symbol(self, symbol, period, intelligence, fear_greed, signal):
                processed.append((symbol, period))
                return {"enabled": True, "coins": {symbol: "ok"}}

        svc = AIQueueService(db, repo, Provider(), FixedClock("2026-01-01T00:00:00Z"))
        svc.enqueue(1, [("4h", "BTC/USDT"), ("4h", "ETH/USDT"), ("1h", "BTC/USDT"), ("1h", "ETH/USDT")])
        # snapshot required for process_job; insert minimal snapshots for version 1
        for version in (1,):
            db.save_signal_snapshot({
                "version": version, "generated_at": "2026-01-01T00:00:00Z",
                "signals": {}, "realtime_status": {},
                "strategies": {
                    "4h": {"signals": {"BTC/USDT": {}, "ETH/USDT": {}}, "ai_analyses": {}, "ai_status": {}},
                    "1h": {"signals": {"BTC/USDT": {}, "ETH/USDT": {}}, "ai_analyses": {}, "ai_status": {}},
                },
                "intelligence": {}, "fear_greed": {},
            }, trigger="test")
        assert svc.run_pending() == 4
        assert processed == [("BTC/USDT", "4h"), ("ETH/USDT", "4h"), ("BTC/USDT", "1h"), ("ETH/USDT", "1h")]
        # new version supersedes old pending
        svc.enqueue(2, [("4h", "BTC/USDT")])
        db.save_signal_snapshot({
            "version": 2, "generated_at": "2026-01-01T01:00:00Z",
            "signals": {}, "realtime_status": {},
            "strategies": {"4h": {"signals": {"BTC/USDT": {}}, "ai_analyses": {}, "ai_status": {}},
                           "1h": {"signals": {}, "ai_analyses": {}, "ai_status": {}}},
            "intelligence": {}, "fear_greed": {},
        }, trigger="test")
        # enqueue pending old? make version 3 and check version 2 pending becomes error
        svc.enqueue(3, [("4h", "ETH/USDT")])
        status = repo.status_map(2)
        assert status["4h"]["BTC/USDT"] == "error"
        # restart reset unfinished
        svc.enqueue(4, [("4h", "BTC/USDT")])
        assert repo.reset_unfinished_on_startup() >= 1
        summary = repo.summary()
        assert set(summary) >= {"pending", "running", "done", "error", "current"}
    finally:
        db.close()
