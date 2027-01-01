"""Dual-strategy signal pipeline service (4H + 1H, derivatives beta, AI queue)."""
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.domain.services.derivatives_service import apply_derivatives_to_signal

logger = logging.getLogger(__name__)


class SignalPipelineService:
    def __init__(
        self,
        db,
        coordinator,
        ai_queue,
        derivative_service,
        clock,
        collector=None,
        aggregator_factory=None,
        swing_factory=None,
        short_factory=None,
        realtime_fetcher=None,
        intelligence_fetcher=None,
        fear_greed_fetcher=None,
        config_provider=None,
        previous_signals=None,
    ):
        self.db = db
        self.coordinator = coordinator
        self.ai_queue = ai_queue
        self.derivative_service = derivative_service
        self.clock = clock
        self.collector = collector
        self.aggregator_factory = aggregator_factory
        self.swing_factory = swing_factory
        self.short_factory = short_factory
        self.realtime_fetcher = realtime_fetcher
        self.intelligence_fetcher = intelligence_fetcher
        self.fear_greed_fetcher = fear_greed_fetcher
        self.config_provider = config_provider
        self.previous_signals = previous_signals

    def _deps(self):
        if self.config_provider is None:
            self.config_provider = lambda key, default=None: default
        if self.collector is None:
            from pipeline.kline_collector import KlineCollector
            self.collector = KlineCollector(self.db)
        if self.aggregator_factory is None:
            from pipeline.kline_aggregator import KlineAggregator
            self.aggregator_factory = KlineAggregator
        if self.swing_factory is None:
            from pipeline.strategy_4h1h import Strategy4H1H
            from app.domain.strategies.swing_4h import Swing4HStrategy

            def swing_factory(aggregator):
                return Swing4HStrategy(Strategy4H1H(aggregator))
            self.swing_factory = swing_factory
        if self.short_factory is None:
            from app.domain.strategies.short_1h import Short1HStrategy
            self.short_factory = Short1HStrategy
        if self.realtime_fetcher is None:
            from pipeline.collectors import fetch_realtime_tickers
            self.realtime_fetcher = fetch_realtime_tickers
        if self.intelligence_fetcher is None:
            from pipeline.collectors import collect_intelligence
            self.intelligence_fetcher = collect_intelligence
        if self.fear_greed_fetcher is None:
            from pipeline.collectors import fetch_fear_greed_index
            self.fear_greed_fetcher = fetch_fear_greed_index

    def _should_enqueue_ai(self, reason: str) -> bool:
        """自动 AI 仅每 4 小时一次：UTC 0/4/8/12/16/20 的定时流水线；手动刷新不自动分析。"""
        if reason != "scheduled":
            return False
        now = datetime.now(timezone.utc)
        if hasattr(self.clock, "now_utc"):
            now = self.clock.now_utc()
        return now.astimezone(timezone.utc).hour % 4 == 0

    def _extract_sentiment(self, result: Dict[str, Any]) -> str:
        from pipeline.runner import _extract_sentiment
        return _extract_sentiment(result)

    async def run(self, reason: str = "scheduled", owner: Optional[str] = None) -> Dict[str, Any]:
        self._deps()
        from pipeline.freshness import check_kline_freshness
        from pipeline.realtime import build_realtime_block, latest_closed_30m_close
        from pipeline.runner import (
            LATEST_SIGNAL_FILE,
            _extract_sentiment,
            append_history,
            atomic_write_json,
            get_next_version,
        )

        try:
            self.coordinator.set_step("1/7 正在采集 30m K线数据")
            collection_result = await self.collector.collect_all_symbols()
            self.coordinator.set_step("2/7 正在清理过期数据")
            cleanup_stats = self.db.cleanup_expired_data()
            symbols = list(self.config_provider("symbols", ["BTC/USDT", "ETH/USDT", "SOL/USDT"]))

            self.coordinator.set_step("3/7 正在获取实时参照价")
            realtime = await self.realtime_fetcher(symbols)
            ok_symbols = [s for s in symbols if (realtime.get(s) or {}).get("success")]
            failed_symbols = [s for s in symbols if s not in ok_symbols]

            self.coordinator.set_step("4/7 正在计算 4H/1H 策略")
            aggregator = self.aggregator_factory(self.db)
            swing = self.swing_factory(aggregator)
            short = self.short_factory(aggregator)
            atr_sl = float(self.config_provider("atr_sl_multiplier", 1.5))
            atr_tp = float(self.config_provider("atr_tp_multiplier", 3.0))
            now_ms = self.clock.now_ms()

            signals_4h: Dict[str, Any] = {}
            signals_1h: Dict[str, Any] = {}
            collection_by_symbol = collection_result.get("results") or {}

            for symbol in symbols:
                collect_info = collection_by_symbol.get(symbol) or {}
                if not collect_info.get("success"):
                    err = str(collect_info.get("error") or "采集失败")[:200]
                    stale = {
                        "symbol": symbol,
                        "status": "stale_data",
                        "error": f"K线采集失败，暂不给出策略：{err}",
                    }
                    signals_4h[symbol] = dict(stale, strategy_mode="4h")
                    signals_1h[symbol] = dict(stale, strategy_mode="1h")
                    continue
                if symbol in failed_symbols:
                    no_rt = {
                        "symbol": symbol,
                        "status": "no_realtime",
                        "error": "实时价拉取失败，暂不给出策略（非最新数据，仅供参考）",
                    }
                    signals_4h[symbol] = dict(no_rt, strategy_mode="4h")
                    signals_1h[symbol] = dict(no_rt, strategy_mode="1h")
                    continue
                fresh, stale_reason = check_kline_freshness(self.db, symbol, now_ms)
                if not fresh:
                    stale = {
                        "symbol": symbol,
                        "status": "stale_data",
                        "error": stale_reason or "K线数据过期，暂不给出策略",
                    }
                    signals_4h[symbol] = dict(stale, strategy_mode="4h")
                    signals_1h[symbol] = dict(stale, strategy_mode="1h")
                    continue

                exchange = collect_info.get("exchange")
                derivatives = {}
                try:
                    derivatives = self.derivative_service.collect(symbol, exchange)
                except Exception:
                    derivatives = {"symbol": symbol, "available": False, "errors": ["derivative service failed"]}
                deriv_config = self.derivative_service._config() if hasattr(self.derivative_service, "_config") else None

                for target, strategy, mode in (
                    (signals_4h, swing, "4h"),
                    (signals_1h, short, "1h"),
                ):
                    try:
                        sig = strategy.generate_signal(symbol, atr_sl, atr_tp)
                        if "error" not in sig:
                            sig["data_source"] = exchange or "unknown"
                            sig["realtime"] = build_realtime_block(
                                realtime[symbol], sig, latest_closed_30m_close(self.db, symbol)
                            )
                            sig = apply_derivatives_to_signal(sig, derivatives, deriv_config)
                        else:
                            sig.setdefault("strategy_mode", mode)
                        target[symbol] = sig
                    except Exception as exc:
                        logger.error(f"[策略计算] {symbol} {mode} 失败: {exc}")
                        target[symbol] = {
                            "symbol": symbol,
                            "strategy_mode": mode,
                            "error": str(exc)[:200],
                        }

            self.coordinator.set_step("5/7 正在采集金融情报")
            intelligence = await self.intelligence_fetcher()
            fear_greed = await self.fear_greed_fetcher()

            self.coordinator.set_step("6/7 正在写入信号快照")
            version = get_next_version()
            enqueue_ai = self._should_enqueue_ai(reason)
            ai_status = {
                "4h": ({s: ("pending" if "error" not in sig else "skipped") for s, sig in signals_4h.items()} if enqueue_ai else {}),
                "1h": ({s: ("pending" if "error" not in sig else "skipped") for s, sig in signals_1h.items()} if enqueue_ai else {}),
            }
            result = {
                "version": version,
                "generated_at": self.clock.now_iso(),
                "collection_stats": collection_result,
                "cleanup_stats": cleanup_stats,
                "realtime_status": {"ok": ok_symbols, "failed": failed_symbols},
                "strategies": {
                    "4h": {"signals": signals_4h, "ai_analyses": {}, "ai_status": ai_status["4h"]},
                    "1h": {"signals": signals_1h, "ai_analyses": {}, "ai_status": ai_status["1h"]},
                },
                "signals": signals_4h,
                "ai_analyses": {},
                "intelligence": intelligence,
                "fear_greed": fear_greed,
                "db_size_mb": round(self.db.get_database_size() / 1024 / 1024, 2),
            }
            atomic_write_json(LATEST_SIGNAL_FILE, result)
            try:
                self.db.save_signal_snapshot(result, trigger=reason)
            except Exception as exc:
                logger.error(f"[快照] 保存失败: {exc}")
            append_history({
                "version": version,
                "generated_at": result["generated_at"],
                "sentiment": _extract_sentiment(result),
                "signals_summary": {
                    symbol: {
                        "direction": sig.get("direction_4h", {}).get("direction", "unknown")
                        if "error" not in sig else "error",
                        **({"error": sig["error"]} if "error" in sig else {}),
                    }
                    for symbol, sig in signals_4h.items()
                },
            })

            self.coordinator.set_step("7/7 正在排队 AI 分析")
            if enqueue_ai:
                jobs = []
                for mode, signals in (("4h", signals_4h), ("1h", signals_1h)):
                    for s, sig in signals.items():
                        if "error" not in sig:
                            jobs.append((mode, s))
                if self.ai_queue is not None:
                    self.ai_queue.enqueue(version, jobs)
            else:
                # 作废旧版本未完成的 AI 任务，避免新版本出来后仍在消耗 AI 调用
                if self.ai_queue is not None:
                    self.ai_queue.enqueue(version, [])
                logger.info("[AI 队列] 本轮非自动分析时点（每 4 小时一次），跳过排队")
            self.coordinator.set_step("完成")
            return result
        except Exception as exc:
            self.coordinator.set_error(f"流水线执行失败: {exc}", owner)
            raise
        finally:
            self.coordinator.finish(owner)
