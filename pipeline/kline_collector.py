"""
L1 原子采集：冷启动回填 + 增量更新 + 交易所回退 + 速率限制
"""
import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Any
import logging

from database import DatabaseManager
from storage import get_config_value
from pipeline.exchanges import exchange_candidates, make_exchange, resolve_symbol

logger = logging.getLogger(__name__)

RATE_LIMIT_INTERVAL = 0.2
COLD_START_BACKFILL_1D = 365 * 3  # 3 年 1D 历史
COLD_START_BACKFILL_30M = 30  # 30 天 30m 历史（4H 聚合需 >=144 根，约 24 天）
INCREMENTAL_BARS = 6
COLD_START_COOLDOWN_SECONDS = 3600
MAX_PAGES = 100
MIN_30M_BARS_FOR_STRATEGY = 144 * 8  # 144 根 4H = 1152 根 30m
MAX_ALLOWED_GAP_MS = 6 * 60 * 60 * 1000

TF_MS = {
    "30m": 30 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}


class KlineCollector:
    def __init__(self, db: DatabaseManager):
        self.db = db
        self._exchanges: Dict[str, Any] = {}
        self._last_request_time = 0.0

    def _get_exchange(self, name: str):
        """按候选名称懒加载交易所实例并加载市场。"""
        exchange = self._exchanges.get(name)
        if exchange is None:
            exchange = make_exchange(name)
            exchange.load_markets()
            self._exchanges[name] = exchange
        return exchange

    async def _rate_limited_fetch(
        self,
        exchange,
        symbol: str,
        timeframe: str,
        since: Optional[int] = None,
        limit: int = 1000,
    ) -> List[List]:
        """带速率限制的 K 线采集（一次调用只请求一次，不重试）。"""
        elapsed = time.time() - self._last_request_time
        if elapsed < RATE_LIMIT_INTERVAL:
            await asyncio.sleep(RATE_LIMIT_INTERVAL - elapsed)

        ohlcv = await asyncio.to_thread(
            exchange.fetch_ohlcv, symbol, timeframe, since, limit
        )
        self._last_request_time = time.time()
        return ohlcv or []

    async def _fetch_paginated(
        self,
        exchange,
        symbol: str,
        timeframe: str,
        start_ms: int,
        now_ms: int,
    ) -> List[List]:
        """按时间推进分页，只保留已收盘 K 线，不依赖单页返回数量判断结束。"""
        tf_ms = TF_MS[timeframe]
        since = start_ms
        by_ts: Dict[int, List] = {}
        previous_last = -1

        for _ in range(MAX_PAGES):
            batch = await self._rate_limited_fetch(
                exchange, symbol, timeframe, since=since, limit=1000
            )
            if not batch:
                break

            last_ts = max(int(k[0]) for k in batch)
            for k in batch:
                ts = int(k[0])
                if ts + tf_ms <= now_ms:
                    by_ts[ts] = k

            next_since = last_ts + tf_ms
            if last_ts <= previous_last or next_since <= since or next_since >= now_ms:
                break
            previous_last = last_ts
            since = next_since

        return [by_ts[ts] for ts in sorted(by_ts)]

    def _is_cold_start(self, symbol: str) -> bool:
        """冷启动判定：最近无数据，或 30m 历史数量/连续性不足。"""
        now = datetime.now(timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        cutoff = int((now - timedelta(hours=24)).timestamp() * 1000)
        recent = self.db.get_klines_30m(symbol, cutoff, now_ms, limit=1)
        if len(recent) == 0:
            return True

        window_start = int(
            (now - timedelta(days=COLD_START_BACKFILL_30M)).timestamp() * 1000
        )
        rows = self.db.conn.execute(
            """
            SELECT open_time FROM klines_30m
            WHERE symbol = ? AND open_time >= ? AND open_time <= ?
            ORDER BY open_time ASC
            """,
            (symbol, window_start, now_ms),
        ).fetchall()
        expected = COLD_START_BACKFILL_30M * 48
        if len(rows) < int(expected * 0.9):
            return True

        previous = None
        for row in rows:
            ts = int(row["open_time"])
            if previous is not None and ts - previous > MAX_ALLOWED_GAP_MS:
                return True
            previous = ts
        return False

    def _cold_start_last(self, symbol: str) -> Optional[float]:
        try:
            row = self.db.conn.execute(
                "SELECT value FROM metadata WHERE key = ?",
                (f"cold_start_last:{symbol}",),
            ).fetchone()
            return float(row["value"]) if row else None
        except Exception:
            return None

    def _mark_cold_start_attempt(self, symbol: str, ts: float):
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO metadata (key, value, updated_at)
                VALUES (?, ?, ?)
                """,
                (f"cold_start_last:{symbol}", str(ts), now_iso),
            )

    async def _backfill_history(self, symbol: str) -> Dict[str, Any]:
        """冷启动回填：1D 3 年 + 30m 30 天；候选交易所中选最完整结果。"""
        now = datetime.now(timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        start_1d = int((now - timedelta(days=COLD_START_BACKFILL_1D)).timestamp() * 1000)
        start_30m = int((now - timedelta(days=COLD_START_BACKFILL_30M)).timestamp() * 1000)

        best_1d = None  # (exchange_name, bars)
        best_30m = None
        errors: List[str] = []

        for name in exchange_candidates():
            try:
                exchange = self._get_exchange(name)
                resolved = resolve_symbol(exchange, symbol)
                bars_1d = await self._fetch_paginated(
                    exchange, resolved, "1d", start_1d, now_ms
                )
                bars_30m = await self._fetch_paginated(
                    exchange, resolved, "30m", start_30m, now_ms
                )
            except Exception as e:
                errors.append(f"{name}: {str(e).splitlines()[0][:160]}")
                continue

            if bars_1d and (best_1d is None or len(bars_1d) > len(best_1d[1])):
                best_1d = (name, bars_1d)
            if bars_30m and (best_30m is None or len(bars_30m) > len(best_30m[1])):
                best_30m = (name, bars_30m)

            complete_1d = best_1d and len(best_1d[1]) >= COLD_START_BACKFILL_1D - 5
            enough_30m = best_30m and len(best_30m[1]) >= MIN_30M_BARS_FOR_STRATEGY
            if complete_1d and enough_30m:
                break

        bars_1d_updated = (
            self.db.upsert_klines_1d(symbol, best_1d[1]) if best_1d is not None else 0
        )
        bars_30m_updated = (
            self.db.upsert_klines_30m(symbol, best_30m[1]) if best_30m is not None else 0
        )

        warnings: List[str] = []
        if best_1d is None:
            warnings.append("1D 历史数据未获取")
        elif len(best_1d[1]) < COLD_START_BACKFILL_1D - 5:
            warnings.append(
                f"1D 历史数据不足（{len(best_1d[1])} 根，目标约 {COLD_START_BACKFILL_1D} 根）"
            )
        if errors:
            warnings.append("部分交易所失败: " + " | ".join(errors))

        exchange_name = (
            best_30m[0] if best_30m is not None else (best_1d[0] if best_1d is not None else None)
        )
        result: Dict[str, Any] = {
            "symbol": symbol,
            "mode": "cold_start",
            "exchange": exchange_name,
            "bars_1d": len(best_1d[1]) if best_1d is not None else 0,
            "bars_30m": len(best_30m[1]) if best_30m is not None else 0,
            "bars_1d_updated": bars_1d_updated,
            "bars_30m_updated": bars_30m_updated,
            "warnings": warnings,
        }

        if best_30m is None or len(best_30m[1]) < MIN_30M_BARS_FOR_STRATEGY:
            count = len(best_30m[1]) if best_30m is not None else 0
            result["success"] = False
            result["error"] = (
                f"30m K 线数量不足（{count} 根，至少需要 {MIN_30M_BARS_FOR_STRATEGY} 根）"
            )
        else:
            result["success"] = True
        return result

    async def _incremental_update(self, symbol: str) -> Dict[str, Any]:
        """增量更新：按候选交易所依次尝试，取最近已收盘 30m K 线。"""
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        errors: List[str] = []

        for name in exchange_candidates():
            try:
                exchange = self._get_exchange(name)
                resolved = resolve_symbol(exchange, symbol)
                klines = await self._rate_limited_fetch(
                    exchange, resolved, "30m", since=None, limit=INCREMENTAL_BARS + 1
                )
                tf_ms = TF_MS["30m"]
                closed = [
                    k for k in klines if int(k[0]) + tf_ms <= now_ms
                ][-INCREMENTAL_BARS:]
                if not closed:
                    raise ValueError("未返回已收盘 30m K 线")
                bars_updated = self.db.upsert_klines_30m(symbol, closed)
                return {
                    "symbol": symbol,
                    "mode": "incremental",
                    "exchange": name,
                    "bars_updated": bars_updated,
                    "success": True,
                }
            except Exception as e:
                errors.append(f"{name}: {str(e).splitlines()[0][:160]}")

        return {
            "symbol": symbol,
            "success": False,
            "error": " | ".join(errors) or "无可用交易所",
        }

    async def collect_symbol(self, symbol: str) -> Dict[str, Any]:
        """采集单个币种（隔离异常）"""
        try:
            if self._is_cold_start(symbol):
                now_ts = time.time()
                last = self._cold_start_last(symbol)
                if last is not None and now_ts - last < COLD_START_COOLDOWN_SECONDS:
                    return {
                        "symbol": symbol,
                        "success": False,
                        "error": "30m K 线数据不足，冷启动回填冷却中",
                    }
                self._mark_cold_start_attempt(symbol, now_ts)
                return await self._backfill_history(symbol)
            return await self._incremental_update(symbol)
        except Exception as e:
            logger.error(f"[采集失败] {symbol}: {e}")
            return {"symbol": symbol, "success": False, "error": str(e)[:200]}

    async def collect_all_symbols(self) -> Dict[str, Any]:
        """并发采集所有币种"""
        symbols = get_config_value("symbols", ["BTC/USDT", "ETH/USDT", "SOL/USDT"])
        results = await asyncio.gather(*[self.collect_symbol(symbol) for symbol in symbols])

        return {
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "results": {r["symbol"]: r for r in results},
            "success_count": sum(1 for r in results if r.get("success")),
            "failure_count": sum(1 for r in results if not r.get("success")),
        }
