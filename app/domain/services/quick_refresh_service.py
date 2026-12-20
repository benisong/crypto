"""Quick refresh service for clicking '计算': memory-only Kline refresh + selected mode strategy."""
import asyncio
import json
import time
from typing import Any, Dict, List, Optional

from app.domain.services.derivatives_service import apply_derivatives_to_signal


class RefreshError(RuntimeError):
    pass


class RefreshTimeout(RefreshError):
    pass


class QuickRefreshService:
    def __init__(
        self,
        db,
        coordinator,
        planner_service,
        fetcher,
        clock,
        realtime_fetcher=None,
        config_provider=None,
        latest_file=None,
        swing_factory=None,
        short_factory=None,
        derivative_service=None,
    ):
        self.db = db
        self.coordinator = coordinator
        self.planner_service = planner_service
        self.fetcher = fetcher
        self.clock = clock
        self.realtime_fetcher = realtime_fetcher
        self.config_provider = config_provider
        self.latest_file = latest_file
        self.swing_factory = swing_factory
        self.short_factory = short_factory
        self.derivative_service = derivative_service

    def _deps(self):
        if self.config_provider is None:
            self.config_provider = lambda key, default=None: default
        if self.realtime_fetcher is None:
            from pipeline.collectors import fetch_realtime_tickers
            self.realtime_fetcher = fetch_realtime_tickers
        if self.latest_file is None:
            from pipeline.runner import LATEST_SIGNAL_FILE
            self.latest_file = LATEST_SIGNAL_FILE
        if self.swing_factory is None:
            from pipeline.strategy_4h1h import Strategy4H1H
            from app.domain.strategies.swing_4h import Swing4HStrategy

            def swing_factory(aggregator):
                return Swing4HStrategy(Strategy4H1H(aggregator))
            self.swing_factory = swing_factory
        if self.short_factory is None:
            from app.domain.strategies.short_1h import Short1HStrategy
            self.short_factory = Short1HStrategy

    async def _acquire(self, timeout: float = 180.0):
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise RefreshTimeout("系统正在刷新，请稍后再试")
            if not self.coordinator.is_running() and not self.coordinator.is_maintenance():
                ok, why, owner = self.coordinator.try_start("quick_refresh")
                if ok:
                    return owner
            await asyncio.sleep(0.2)

    async def refresh_and_plan(
        self,
        mode: str,
        balance: float,
        leverage: float,
        margin_pct: float = 0.0,
    ) -> Dict[str, Any]:
        self._deps()
        import pandas as pd  # noqa: F401
        from app.adapters.market_data import InMemoryAggregator
        from pipeline.realtime import build_realtime_block

        owner = await self._acquire(180.0)
        try:
            symbols = list(self.config_provider("symbols", ["BTC/USDT", "ETH/USDT", "SOL/USDT"]))
            now_ms = self.clock.now_ms()
            now_iso = self.clock.now_iso()
            tf_ms = 30 * 60 * 1000

            self.coordinator.set_step("快速刷新：拉取最新 30m K 线")
            fetched = await self.fetcher.fetch(symbols, limit=12)
            for s in symbols:
                info = fetched.get(s) or {}
                if not info.get("success"):
                    raise RefreshError(f"K线刷新失败：{s} {info.get('error', '')}")

            merged: Dict[str, List[List]] = {}
            for s in symbols:
                rows = self.db.conn.execute(
                    """
                    SELECT open_time, open, high, low, close, volume FROM klines_30m
                    WHERE symbol = ? AND open_time + 1800000 <= ?
                    ORDER BY open_time DESC LIMIT 1600
                    """,
                    (s, now_ms),
                ).fetchall()
                by_ts: Dict[int, List] = {}
                for row in rows:
                    by_ts[int(row["open_time"])] = [
                        int(row["open_time"]), float(row["open"]), float(row["high"]),
                        float(row["low"]), float(row["close"]), float(row["volume"]),
                    ]
                for k in fetched[s]["bars"]:
                    ts = int(k[0])
                    if ts + tf_ms <= now_ms:
                        by_ts[ts] = [ts, float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])]
                merged[s] = [by_ts[t] for t in sorted(by_ts)]

            self.coordinator.set_step("快速刷新：拉取实时价")
            realtime = await self.realtime_fetcher(symbols)
            if not any((realtime.get(s) or {}).get("success") for s in symbols):
                raise RefreshError("实时价拉取失败，无法获取最新数据")

            aggregator = InMemoryAggregator(merged)
            strategy = self.swing_factory(aggregator) if mode == "4h" else self.short_factory(aggregator)
            atr_sl = float(self.config_provider("atr_sl_multiplier", 1.5))
            atr_tp = float(self.config_provider("atr_tp_multiplier", 3.0))

            signals: Dict[str, Any] = {}
            live_prices: Dict[str, Optional[float]] = {}
            for s in symbols:
                rt = realtime.get(s) or {}
                price = rt.get("price") if rt.get("success") else None
                live_prices[s] = float(price) if price is not None else None
                bars = merged.get(s) or []
                latest_close_ms = (int(bars[-1][0]) + tf_ms) if bars else None
                stale = latest_close_ms is None or (now_ms - latest_close_ms) > 3 * 3600 * 1000
                if stale:
                    signals[s] = {
                        "symbol": s, "strategy_mode": mode, "status": "stale_data",
                        "error": "最新 30m K 线已过期，暂不给出策略",
                    }
                    continue
                if not rt.get("success") or price is None:
                    signals[s] = {
                        "symbol": s, "strategy_mode": mode, "status": "no_realtime",
                        "error": "实时价拉取失败，暂不给出策略",
                    }
                    continue
                try:
                    sig = strategy.generate_signal(s, atr_sl, atr_tp)
                    if "error" not in sig:
                        sig["data_source"] = fetched[s].get("exchange") or "unknown"
                        last_close = float(bars[-1][4]) if bars else None
                        sig["realtime"] = build_realtime_block(rt, sig, last_close)
                        if self.derivative_service is not None:
                            try:
                                derivatives = self.derivative_service.collect(
                                    s, fetched[s].get("exchange")
                                )
                            except Exception:
                                derivatives = {
                                    "symbol": s,
                                    "available": False,
                                    "errors": ["derivative service failed"],
                                }
                            cfg = (
                                self.derivative_service._config()
                                if hasattr(self.derivative_service, "_config")
                                else None
                            )
                            sig = apply_derivatives_to_signal(sig, derivatives, cfg)
                        sig["quick_refresh"] = True
                    else:
                        sig.setdefault("strategy_mode", mode)
                    signals[s] = sig
                except Exception as exc:
                    signals[s] = {"symbol": s, "strategy_mode": mode, "error": str(exc)[:200]}

            # merge into latest persisted signal document (in memory only)
            if self.latest_file is not None and self.latest_file.exists():
                try:
                    doc = json.loads(self.latest_file.read_text(encoding="utf-8"))
                except Exception:
                    doc = {}
            else:
                doc = {}
            strategies = doc.setdefault("strategies", {})
            if "4h" not in strategies and "signals" in doc:
                strategies["4h"] = {
                    "signals": doc.get("signals") or {},
                    "ai_analyses": doc.get("ai_analyses") or {},
                    "ai_status": {},
                }
            for mode_key in ("4h", "1h"):
                strategies.setdefault(mode_key, {"signals": {}, "ai_analyses": {}, "ai_status": {}})
            strategies[mode]["signals"] = signals
            strategies[mode]["ai_stale"] = True
            doc["quick_refreshed_at"] = now_iso
            doc["ai_stale"] = True
            doc["signals"] = strategies["4h"].get("signals") or {}
            doc["ai_analyses"] = strategies["4h"].get("ai_analyses") or {}

            self.coordinator.set_step("快速刷新：计算仓位计划")
            plan = self.planner_service.compute_plan(
                doc, live_prices, balance, leverage, margin_pct,
                mode=mode, signal_age_minutes=0, created_at=now_iso,
            )
            plan["plan_id"] = None
            plan["source"] = "quick_refresh"
            plan["live_prices"] = live_prices
            plan["created_at"] = now_iso
            plan["strategy_mode"] = mode
            return {
                "plan": plan,
                "signal_doc": doc,
                "refreshed_at": now_iso,
                "refresh_status": "ok",
            }
        except Exception:
            raise
        finally:
            self.coordinator.finish(owner)
