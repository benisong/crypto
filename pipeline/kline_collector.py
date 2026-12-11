"""
L1 原子采集：冷启动回填 + 增量更新 + 速率限制
"""
import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Any
import ccxt
import logging

from database import DatabaseManager
from storage import get_config_value
from netutil import ccxt_proxies

logger = logging.getLogger(__name__)

RATE_LIMIT_INTERVAL = 0.2  # Binance 限流：200ms 间隔
COLD_START_BACKFILL_1D = 365  # 1日线回填 365 天
COLD_START_BACKFILL_30M = 30  # 30分钟回填 30 天（4H 由 30m→1H→4H 聚合，需 >=144 根 4H ≈ 24 天）
INCREMENTAL_BARS = 6  # 增量采集最近 6 根（覆盖 3 小时）


class KlineCollector:
    def __init__(self, db: DatabaseManager):
        self.db = db
        self.exchange = None
        self._last_request_time = 0

    def _get_exchange(self) -> ccxt.Exchange:
        """懒加载交易所实例"""
        if self.exchange is None:
            config = {
                "enableRateLimit": True,
                "options": {"defaultType": "future"},
            }
            proxies = ccxt_proxies()
            if proxies:
                config["proxies"] = proxies
            self.exchange = ccxt.binance(config)
            self.exchange.load_markets()
        return self.exchange

    async def _rate_limited_fetch(
        self, symbol: str, timeframe: str, since: Optional[int] = None, limit: int = 1000
    ) -> List[List]:
        """带速率限制的 K 线采集"""
        # 确保距上次请求至少 200ms
        elapsed = time.time() - self._last_request_time
        if elapsed < RATE_LIMIT_INTERVAL:
            await asyncio.sleep(RATE_LIMIT_INTERVAL - elapsed)

        exchange = self._get_exchange()
        ohlcv = await asyncio.to_thread(exchange.fetch_ohlcv, symbol, timeframe, since, limit)
        self._last_request_time = time.time()
        return ohlcv

    def _is_cold_start(self, symbol: str) -> bool:
        """冷启动判定：最近 24 小时无数据，或 30m 历史不足以支撑 4H(>=144 根) 聚合"""
        now = datetime.now(timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        cutoff = int((now - timedelta(hours=24)).timestamp() * 1000)
        recent = self.db.get_klines_30m(symbol, cutoff, now_ms, limit=1)
        if len(recent) == 0:
            return True
        # 历史不足：30m 数据没有覆盖到回填窗口起点附近（留 3 天容差）
        need_from = int(
            (now - timedelta(days=max(1, COLD_START_BACKFILL_30M - 3))).timestamp() * 1000
        )
        old = self.db.get_klines_30m(symbol, 0, need_from, limit=1)
        return len(old) == 0

    async def _backfill_history(self, symbol: str):
        """冷启动回填：1D 回填 365 天，30m 回填 7 天"""
        now = datetime.now(timezone.utc)

        # 回填 1D K线（365 天）
        logger.info(f"[冷启动] {symbol} 回填 1D K线（365天）")
        start_1d = int((now - timedelta(days=COLD_START_BACKFILL_1D)).timestamp() * 1000)
        klines_1d = await self._rate_limited_fetch(symbol, "1d", since=start_1d)
        rows_1d = self.db.upsert_klines_1d(symbol, klines_1d)

        # 回填 30m K线（30 天）。单次 fetch 上限约 1000 根，30 天需 ~1440 根，故分页回补。
        logger.info(f"[冷启动] {symbol} 回填 30m K线（{COLD_START_BACKFILL_30M}天，分页）")
        start_30m = int((now - timedelta(days=COLD_START_BACKFILL_30M)).timestamp() * 1000)
        tf_ms = 30 * 60 * 1000
        now_ms = int(now.timestamp() * 1000)
        all_30m: List[List] = []
        since = start_30m
        for _ in range(10):  # 安全上限（10×1000 根 = ~208 天）
            batch = await self._rate_limited_fetch(symbol, "30m", since=since, limit=1000)
            if not batch:
                break
            all_30m.extend(batch)
            if len(batch) < 1000:
                break
            since = batch[-1][0] + tf_ms
            if since >= now_ms:
                break
        rows_30m = self.db.upsert_klines_30m(symbol, all_30m)

        return rows_1d, rows_30m

    async def _incremental_update(self, symbol: str):
        """增量更新：获取最近 6 根 30m K线（覆盖 3 小时）"""
        klines = await self._rate_limited_fetch(symbol, "30m", limit=INCREMENTAL_BARS + 1)
        # 丢弃最后一根未完结的 K 线
        closed_klines = klines[:-1]
        return self.db.upsert_klines_30m(symbol, closed_klines)

    async def collect_symbol(self, symbol: str) -> Dict[str, Any]:
        """采集单个币种（隔离异常）"""
        try:
            if self._is_cold_start(symbol):
                bars_1d, bars_30m = await self._backfill_history(symbol)
                return {
                    "symbol": symbol,
                    "mode": "cold_start",
                    "bars_1d": bars_1d,
                    "bars_30m": bars_30m,
                    "success": True,
                }
            else:
                bars_updated = await self._incremental_update(symbol)
                return {
                    "symbol": symbol,
                    "mode": "incremental",
                    "bars_updated": bars_updated,
                    "success": True,
                }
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
            "success_count": sum(1 for r in results if r["success"]),
            "failure_count": sum(1 for r in results if not r["success"]),
        }
