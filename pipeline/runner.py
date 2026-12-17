"""
流水线编排、并发控制与历史留痕（2.0 版本：整合数据库层）
"""
import asyncio
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional
import logging

from database import DatabaseManager
from pipeline.kline_collector import KlineCollector
from pipeline.kline_aggregator import KlineAggregator
from pipeline.strategy_4h1h import Strategy4H1H
from pipeline.ai_cache_manager import AICacheManager
from pipeline.collectors import (
    collect_intelligence,
    fetch_fear_greed_index,
    fetch_realtime_tickers,
)
from storage import DATA_DIR, get_config_value

logger = logging.getLogger(__name__)

# 数据库路径
DB_PATH = DATA_DIR / "crypto_signal.db"

LATEST_SIGNAL_FILE = DATA_DIR / "latest_signal.json"
HISTORY_FILE = DATA_DIR / "history_signals.jsonl"
REFRESH_META_FILE = DATA_DIR / "refresh_meta.json"

MAX_HISTORY = 100
SCHEDULED_MIN_GAP_MINUTES = 30

# 并发控制：保证手动刷新与定时任务不会同时运行
_start_guard = threading.Lock()
pipeline_state = {
    "is_running": False,
    "current_step": "",
    "last_error": None,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def update_state(is_running: bool, current_step: str = "", last_error: Optional[str] = None):
    pipeline_state["is_running"] = is_running
    pipeline_state["current_step"] = current_step
    pipeline_state["last_error"] = last_error


def get_next_version() -> int:
    """递增版本号（基于磁盘最新文件）"""
    if not LATEST_SIGNAL_FILE.exists():
        return 1
    try:
        with open(LATEST_SIGNAL_FILE, "r", encoding="utf-8") as f:
            return int(json.load(f).get("version", 0)) + 1
    except Exception:
        return 1


def read_latest_version() -> int:
    if not LATEST_SIGNAL_FILE.exists():
        return 0
    try:
        with open(LATEST_SIGNAL_FILE, "r", encoding="utf-8") as f:
            return int(json.load(f).get("version", 0))
    except Exception:
        return 0


def atomic_write_json(filepath: Path, data: Dict[str, Any]):
    """原子化写入：先写临时文件再 os.replace"""
    def _default(o):
        # 兜底：把 numpy 标量(bool_/float64/int64…)转为原生类型，避免 json 序列化报错
        try:
            import numpy as np  # noqa
            if isinstance(o, np.generic):
                return o.item()
        except Exception:
            pass
        raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")

    temp_path = filepath.with_suffix(filepath.suffix + ".tmp")
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, default=_default)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp_path, filepath)


def append_history(entry: Dict[str, Any]):
    """追加历史记录，自动保留最近 100 条"""
    lines = []
    if HISTORY_FILE.exists():
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()

    lines.append(json.dumps(entry, ensure_ascii=False) + "\n")
    lines = lines[-MAX_HISTORY:]

    temp_path = HISTORY_FILE.with_suffix(".jsonl.tmp")
    with open(temp_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.replace(temp_path, HISTORY_FILE)


def _load_refresh_meta() -> Dict[str, Any]:
    if not REFRESH_META_FILE.exists():
        return {}
    try:
        with open(REFRESH_META_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_refresh_meta(meta: Dict[str, Any]):
    atomic_write_json(REFRESH_META_FILE, meta)


def minutes_since_manual_refresh() -> float:
    meta = _load_refresh_meta()
    last = meta.get("last_manual_refresh")
    if not last:
        return float("inf")
    try:
        then = datetime.fromisoformat(last.replace("Z", "+00:00"))
    except Exception:
        return float("inf")
    return (datetime.now(timezone.utc) - then).total_seconds() / 60.0


def _mark_manual_refresh():
    meta = _load_refresh_meta()
    meta["last_manual_refresh"] = _now_iso()
    _save_refresh_meta(meta)


def _latest_closed_30m_close(db: DatabaseManager, symbol: str) -> Optional[float]:
    """数据库里最新一根已收盘 30m 的收盘价（用于计算实时价偏离度）"""
    try:
        row = db.conn.execute(
            "SELECT close FROM klines_30m WHERE symbol = ? ORDER BY open_time DESC LIMIT 1",
            (symbol,),
        ).fetchone()
        return float(row["close"]) if row else None
    except Exception:
        return None


def _build_realtime_block(
    rt: Dict[str, Any],
    signal: Dict[str, Any],
    last_close: Optional[float],
) -> Dict[str, Any]:
    """
    组装实时参照价：价格、来源、时间、所属 30m 区间、相对关键位的位置。
    仅用于 1H/短期参照；4H 趋势始终基于 30m 聚合的已收盘 K 线。
    """
    now = datetime.now(timezone.utc)
    start = now.replace(minute=0 if now.minute < 30 else 30, second=0, microsecond=0)
    end = start + timedelta(minutes=30)

    price = float(rt["price"])
    t1 = signal.get("timing_1h") or {}
    rl = signal.get("risk_levels") or {}

    position: Dict[str, Any] = {}
    if last_close:
        position["vs_last_close_pct"] = round((price - last_close) / last_close * 100, 3)
    ema21 = t1.get("ema21")
    if ema21:
        position["vs_ema21_pct"] = round((price - ema21) / ema21 * 100, 3)
    bb_upper, bb_lower = t1.get("bb_upper"), t1.get("bb_lower")
    if bb_upper is not None and bb_lower is not None and bb_upper > bb_lower:
        pct_b = (price - bb_lower) / (bb_upper - bb_lower)
        position["bb_pct_b"] = round(pct_b, 3)
        position["bb_zone"] = (
            "下轨下方" if pct_b < 0
            else "下轨-中轨" if pct_b < 0.5
            else "中轨-上轨" if pct_b <= 1
            else "上轨上方"
        )
    for key, label in (
        ("stop_loss", "stop_loss"),
        ("take_profit_1", "tp1"),
        ("take_profit_2", "tp2"),
    ):
        level = rl.get(key)
        if level:
            position[f"vs_{label}_pct"] = round((price - level) / level * 100, 3)

    return {
        "price": price,
        "source": "ticker",
        "ts": rt.get("ts") or _now_iso(),
        "exchange": rt.get("exchange"),
        "kline_range": f"{start.strftime('%H:%M')}-{end.strftime('%H:%M')}",
        "position": position,
    }


async def _run_pipeline_async(reason: str = "manual") -> Dict[str, Any]:
    # 初始化数据库
    db = DatabaseManager(DB_PATH)

    # 步骤 1：L1 采集 30m K线（只存 0/30 分整点的已收盘数据）
    update_state(True, "1/6 正在采集 30m K线数据")
    collector = KlineCollector(db)
    collection_result = await collector.collect_all_symbols()
    logger.info(f"[采集] 完成：成功 {collection_result['success_count']}，失败 {collection_result['failure_count']}")

    # 步骤 2：清理过期数据
    update_state(True, "2/6 正在清理过期数据")
    cleanup_stats = db.cleanup_expired_data()
    logger.info(f"[清理] 30m: {cleanup_stats['klines_30m_deleted']} 条，1d: {cleanup_stats['klines_1d_deleted']} 条")

    symbols = get_config_value("symbols", ["BTC/USDT", "ETH/USDT", "SOL/USDT"])

    # 步骤 3：拉取实时参照价（仅 1H/短期参照；拉不到的币种不出策略、不做 AI）
    update_state(True, "3/6 正在获取实时参照价")
    realtime = await fetch_realtime_tickers(symbols)
    ok_symbols = [s for s in symbols if (realtime.get(s) or {}).get("success")]
    failed_symbols = [s for s in symbols if s not in ok_symbols]
    logger.info(
        f"[实时价] 成功 {len(ok_symbols)} 个，失败 {len(failed_symbols)} 个"
        + (f"（{', '.join(failed_symbols)}）" if failed_symbols else "")
    )

    # 步骤 4：L2 聚合 + 策略计算（4H 只用 30m 聚合收盘数据；实时价只进 1H 参照块）
    update_state(True, "4/6 正在计算多周期策略")
    aggregator = KlineAggregator(db)
    strategy = Strategy4H1H(aggregator)

    atr_sl = float(get_config_value("atr_sl_multiplier", 1.5))
    atr_tp = float(get_config_value("atr_tp_multiplier", 3.0))

    signals: Dict[str, Any] = {}

    for symbol in symbols:
        if symbol in failed_symbols:
            signals[symbol] = {
                "symbol": symbol,
                "status": "no_realtime",
                "error": "实时价拉取失败，暂不给出策略（非最新数据，仅供参考）",
            }
            continue
        try:
            signal = strategy.generate_signal(symbol, atr_sl, atr_tp)
            if "error" not in signal:
                signal["realtime"] = _build_realtime_block(
                    realtime[symbol],
                    signal,
                    _latest_closed_30m_close(db, symbol),
                )
            signals[symbol] = signal
        except Exception as e:
            logger.error(f"[策略计算] {symbol} 失败: {e}")
            signals[symbol] = {"symbol": symbol, "error": str(e)[:200]}

    # 步骤 5：采集情报
    update_state(True, "5/6 正在采集金融情报")
    intelligence = await collect_intelligence()
    fear_greed = await fetch_fear_greed_index()

    # 步骤 6：AI 分析（只对拿到实时价的币种执行；无实时价不调模型，省 token）
    update_state(True, "6/6 正在生成 AI 分析")
    cache_manager = AICacheManager(db)

    ai_analyses: Dict[str, Any] = {}
    for symbol, signal in signals.items():
        if "error" not in signal and "realtime" in signal:
            try:
                ai_analyses[symbol] = await cache_manager.get_or_generate_ai_analysis(
                    symbol, "4h", intelligence, fear_greed, signal
                )
            except Exception as e:
                logger.error(f"[AI 分析] {symbol} 失败: {e}")
                ai_analyses[symbol] = {"error": str(e)[:200]}

    version = get_next_version()
    result = {
        "version": version,
        "generated_at": _now_iso(),
        "collection_stats": collection_result,
        "cleanup_stats": cleanup_stats,
        "realtime_status": {
            "ok": ok_symbols,
            "failed": failed_symbols,
        },
        "signals": signals,
        "ai_analyses": ai_analyses,
        "intelligence": intelligence,
        "fear_greed": fear_greed,
        "db_size_mb": round(db.get_database_size() / 1024 / 1024, 2),
    }

    # 兼容性：写入 latest_signal.json
    atomic_write_json(LATEST_SIGNAL_FILE, result)

    # 完整信号快照落库（永久保留，供仓位计划/复盘关联）
    try:
        db.save_signal_snapshot(result, trigger=reason)
    except Exception as e:
        logger.error(f"[快照] 保存失败: {e}")

    append_history({
        "version": version,
        "generated_at": result["generated_at"],
        "signals_summary": {
            symbol: {
                "direction": sig.get("direction_4h", {}).get("direction", "unknown")
                if "error" not in sig
                else "error",
                **({"error": sig["error"]} if "error" in sig else {}),
            }
            for symbol, sig in signals.items()
        },
    })

    update_state(False, "完成")
    return result


def execute_pipeline(reason: str = "manual") -> Dict[str, Any]:
    """在调用线程内执行完整流水线（供后台线程 / 定时任务调用）"""
    try:
        result = asyncio.run(_run_pipeline_async(reason))
        if reason == "manual":
            _mark_manual_refresh()
        return result
    except Exception as e:
        update_state(False, "", f"流水线执行失败: {e}")
        raise
    finally:
        pipeline_state["is_running"] = False


def try_start(reason: str = "manual") -> tuple[bool, str]:
    """
    原子化抢占执行权。
    返回 (是否启动, 失败原因)
    """
    with _start_guard:
        if pipeline_state["is_running"]:
            return False, "流水线正在运行中"

        if reason == "scheduled":
            gap = minutes_since_manual_refresh()
            if gap < SCHEDULED_MIN_GAP_MINUTES:
                return False, f"距上次手动刷新仅 {gap:.0f} 分钟，跳过本次定时任务"

        pipeline_state["is_running"] = True
        pipeline_state["current_step"] = "0/3 准备中"
        pipeline_state["last_error"] = None
        return True, ""


def run_pipeline_sync(reason: str = "manual") -> Dict[str, Any]:
    """同步执行入口（内部会做并发与跳过判断）"""
    started, why = try_start(reason)
    if not started:
        raise RuntimeError(why)
    return execute_pipeline(reason=reason)
