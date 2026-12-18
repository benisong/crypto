import asyncio
from datetime import datetime, timezone

import pipeline.kline_collector as kc
from pipeline.kline_collector import KlineCollector, MIN_30M_BARS_FOR_STRATEGY


TF_30M = 30 * 60 * 1000
TF_1D = 24 * 60 * 60 * 1000


class FakePageExchange:
    def __init__(self, now_ms, bars_by_tf, max_page=100):
        self.now_ms = now_ms
        self.bars_by_tf = bars_by_tf
        self.max_page = max_page
        self.calls = []

    def fetch_ohlcv(self, symbol, timeframe, since=None, limit=1000):
        self.calls.append((timeframe, since, limit))
        start_ms = self.bars_by_tf[timeframe][0]
        total = self.bars_by_tf[timeframe][1]
        tf = TF_1D if timeframe == "1d" else TF_30M
        if since is None:
            since = start_ms
        out = []
        count = min(limit, self.max_page)
        for i in range(count):
            ts = since + i * tf
            if ts >= start_ms + total * tf:
                break
            out.append([ts, 1.0, 1.1, 0.9, 1.0, 10.0])
        return out


def _setup_common(monkeypatch, collector):
    monkeypatch.setattr(kc, "RATE_LIMIT_INTERVAL", 0)
    return collector


def test_fetch_paginated_does_not_stop_on_small_pages(tmp_path, monkeypatch):
    from database import DatabaseManager

    db = DatabaseManager(tmp_path / "c.db")
    try:
        collector = _setup_common(monkeypatch, KlineCollector(db))
        now_ms = 2_000_000_000_000
        total = 480
        start_ms = now_ms - total * TF_30M
        exchange = FakePageExchange(now_ms, {"30m": (start_ms, total + 1)}, max_page=100)
        bars = asyncio.run(
            collector._fetch_paginated(exchange, "BTC/USDT", "30m", start_ms, now_ms)
        )
        # 480 根已收盘 + 1 根当前未完成（被过滤）；单页 100 根不应提前停止
        assert len(bars) == total
        assert all(int(b[0]) + TF_30M <= now_ms for b in bars)
        assert len(exchange.calls) >= 5
    finally:
        db.close()


def test_is_cold_start_detects_middle_gap(tmp_path):
    from database import DatabaseManager

    db = DatabaseManager(tmp_path / "c2.db")
    try:
        collector = KlineCollector(db)
        now = datetime.now(timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        recent_ts = (now_ms // TF_30M) * TF_30M - TF_30M
        old_ts = recent_ts - 29 * TF_1D
        for ts in (old_ts, recent_ts):
            db.upsert_klines_30m("BTC/USDT", [[ts, 1, 1, 1, 1, 10]])
        # 旧实现只检查首尾会误判为不冷启动，新实现按覆盖数量/缺口应判定冷启动
        assert collector._is_cold_start("BTC/USDT") is True
    finally:
        db.close()


def test_cold_start_cooldown_skips_backfill(tmp_path):
    from database import DatabaseManager

    db = DatabaseManager(tmp_path / "c3.db")
    try:
        collector = KlineCollector(db)
        collector._mark_cold_start_attempt("BTC/USDT", datetime.now(timezone.utc).timestamp())
        result = asyncio.run(collector.collect_symbol("BTC/USDT"))
        assert result["success"] is False
        assert "冷却" in result["error"]
    finally:
        db.close()


def test_backfill_prefers_more_complete_1d_exchange(tmp_path, monkeypatch):
    from database import DatabaseManager

    db = DatabaseManager(tmp_path / "c4.db")
    try:
        collector = _setup_common(monkeypatch, KlineCollector(db))
        now = datetime.now(timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        start_1d = now_ms - 1095 * TF_1D
        start_30m = now_ms - 30 * 48 * TF_30M
        exchanges = {
            "binance": FakePageExchange(
                now_ms, {"1d": (start_1d, 100 + 1), "30m": (start_30m, 1200)}, max_page=1000
            ),
            "okx": FakePageExchange(
                now_ms, {"1d": (start_1d, 220), "30m": (start_30m, 1200)}, max_page=1000
            ),
        }
        monkeypatch.setattr(kc, "exchange_candidates", lambda: ["binance", "okx"])
        collector._get_exchange = lambda name: exchanges[name]
        result = asyncio.run(collector._backfill_history("BTC/USDT"))
        assert result["success"] is True
        rows_1d = db.get_klines_1d("BTC/USDT", 0, now_ms + TF_1D)
        assert len(rows_1d) == 220
        assert result["bars_30m"] == 1200
    finally:
        db.close()


def test_backfill_fails_when_30m_insufficient(tmp_path, monkeypatch):
    from database import DatabaseManager

    db = DatabaseManager(tmp_path / "c5.db")
    try:
        collector = _setup_common(monkeypatch, KlineCollector(db))
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        start_1d = now_ms - 1095 * TF_1D
        start_30m = now_ms - 30 * 48 * TF_30M
        exchanges = {
            "binance": FakePageExchange(
                now_ms, {"1d": (start_1d, 50), "30m": (start_30m, MIN_30M_BARS_FOR_STRATEGY - 10)}, max_page=1000
            )
        }
        monkeypatch.setattr(kc, "exchange_candidates", lambda: ["binance"])
        collector._get_exchange = lambda name: exchanges[name]
        result = asyncio.run(collector._backfill_history("BTC/USDT"))
        assert result["success"] is False
        assert "数量不足" in result["error"]
    finally:
        db.close()


def test_cleanup_keeps_1d_up_to_1095_days(tmp_path):
    from database import DatabaseManager

    db = DatabaseManager(tmp_path / "c6.db")
    try:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        old_100d = now_ms - 100 * TF_1D
        old_1200d = now_ms - 1200 * TF_1D
        db.upsert_klines_1d("BTC/USDT", [[old_100d, 1, 1, 1, 1, 1], [old_1200d, 1, 1, 1, 1, 1]])
        stats = db.cleanup_expired_data()
        rows = db.get_klines_1d("BTC/USDT", 0, now_ms + TF_1D)
        assert len(rows) == 1
        assert stats["klines_1d_deleted"] == 1
    finally:
        db.close()
