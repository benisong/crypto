"""In-memory market data adapters for quick refresh (never write Klines to DB)."""
import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List

import pandas as pd


class InMemoryAggregator:
    """Builds 1H/4H views from merged closed 30m bars held in memory."""

    def __init__(self, bars_by_symbol: Dict[str, List[List]]):
        self.bars_by_symbol = bars_by_symbol

    def _bars_1h(self, symbol: str) -> List[List]:
        bars = self.bars_by_symbol.get(symbol) or []
        buckets: Dict[int, List[List]] = {}
        for k in bars:
            hour = (int(k[0]) // 3600000) * 3600000
            buckets.setdefault(hour, []).append(k)
        result = []
        for hour in sorted(buckets):
            group = sorted(buckets[hour], key=lambda x: x[0])
            if len(group) != 2:
                continue
            result.append([
                hour,
                group[0][1],
                max(x[2] for x in group),
                min(x[3] for x in group),
                group[-1][4],
                sum(x[5] for x in group),
            ])
        return result

    def _bars_4h(self, symbol: str) -> List[List]:
        bars_1h = self._bars_1h(symbol)
        if not bars_1h:
            return []
        df = pd.DataFrame(bars_1h, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
        df = df.set_index("timestamp")
        df["bars"] = 1
        df_4h = df.resample("4h", label="left", closed="left").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum", "bars": "sum"}
        )
        df_4h = df_4h[df_4h["bars"] == 4].drop(columns=["bars"]).dropna()
        out = []
        for ts, row in df_4h.iterrows():
            out.append([
                int(ts.timestamp() * 1000),
                float(row["open"]), float(row["high"]), float(row["low"]),
                float(row["close"]), float(row["volume"]),
            ])
        return out

    def get_multi_period_ohlcv(self, symbol: str, period: str, bars: int = 120) -> List[List]:
        if period == "1h":
            return self._bars_1h(symbol)[-bars:]
        if period == "4h":
            return self._bars_4h(symbol)[-bars:]
        return []


class CcxtLatestKlineFetcher:
    """Fetch latest closed 30m bars for symbols in memory, using candidate exchanges once."""

    def __init__(self, gateway=None, clock=None):
        if gateway is None:
            from pipeline import exchanges as legacy_exchanges
            gateway = type(
                "Gateway",
                (),
                {
                    "candidates": staticmethod(legacy_exchanges.exchange_candidates),
                    "make_exchange": staticmethod(legacy_exchanges.make_exchange),
                    "resolve_symbol": staticmethod(legacy_exchanges.resolve_symbol),
                },
            )()
        self.gateway = gateway
        self.clock = clock

    async def fetch(self, symbols: List[str], limit: int = 12) -> Dict[str, Dict[str, Any]]:
        return await asyncio.to_thread(self._fetch_sync, symbols, limit)

    def _fetch_sync(self, symbols: List[str], limit: int) -> Dict[str, Dict[str, Any]]:
        now_ms = (
            self.clock.now_ms()
            if self.clock is not None
            else int(datetime.now(timezone.utc).timestamp() * 1000)
        )
        tf_ms = 30 * 60 * 1000
        results: Dict[str, Dict[str, Any]] = {}
        pending = list(symbols)
        errors: Dict[str, List[str]] = {s: [] for s in symbols}

        for name in self.gateway.candidates():
            if not pending:
                break
            try:
                exchange = self.gateway.make_exchange(name, timeout=5000)
                exchange.load_markets()
            except Exception as exc:
                err = f"{name}: {str(exc)[:120]}"
                for s in pending:
                    errors[s].append(err)
                continue
            still_pending = []
            for symbol in pending:
                try:
                    resolved = self.gateway.resolve_symbol(exchange, symbol)
                    raw = exchange.fetch_ohlcv(resolved, "30m", None, limit)
                    closed = [k for k in (raw or []) if int(k[0]) + tf_ms <= now_ms]
                    if not closed:
                        raise ValueError("未返回已收盘 30m K 线")
                    closed = sorted(closed, key=lambda k: int(k[0]))[-limit:]
                    results[symbol] = {"bars": closed, "exchange": name}
                except Exception as exc:
                    errors[symbol].append(f"{name}: {str(exc)[:120]}")
                    still_pending.append(symbol)
            pending = still_pending

        for symbol in symbols:
            if symbol not in results:
                results[symbol] = {
                    "success": False,
                    "bars": [],
                    "error": " | ".join(errors.get(symbol, [])) or "无可用交易所",
                }
            else:
                results[symbol]["success"] = True
        return results
