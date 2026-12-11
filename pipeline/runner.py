"""
流水线编排、并发控制与历史留痕（2.0 版本：整合数据库层）
"""
import asyncio
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional
import logging

from database import DatabaseManager
from pipeline.kline_collector import KlineCollector
from pipeline.kline_aggregator import KlineAggregator
from pipeline.strategy_4h1h import Strategy4H1H
from pipeline.ai_cache_manager import AICacheManager
from pipeline.collectors import collect_intelligence, fetch_fear_greed_index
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


async def _run_pipeline_async() -> Dict[str, Any]:
    # 初始化数据库
    db = DatabaseManager(DB_PATH)

    # 步骤 1：L1 采集 30m K线
    update_state(True, "1/5 正在采集 30m K线数据")
    collector = KlineCollector(db)
    collection_result = await collector.collect_all_symbols()
    logger.info(f"[采集] 完成：成功 {collection_result['success_count']}，失败 {collection_result['failure_count']}")

    # 步骤 2：清理过期数据
    update_state(True, "2/5 正在清理过期数据")
    cleanup_stats = db.cleanup_expired_data()
    logger.info(f"[清理] 30m: {cleanup_stats['klines_30m_deleted']} 条，1d: {cleanup_stats['klines_1d_deleted']} 条")

    # 步骤 3：L2 聚合 + 策略计算
    update_state(True, "3/5 正在计算多周期策略")
    aggregator = KlineAggregator(db)
    strategy = Strategy4H1H(aggregator)

    atr_sl = float(get_config_value("atr_sl_multiplier", 1.5))
    atr_tp = float(get_config_value("atr_tp_multiplier", 3.0))

    symbols = get_config_value("symbols", ["BTC/USDT", "ETH/USDT", "SOL/USDT"])
    signals: Dict[str, Any] = {}

    for symbol in symbols:
        try:
            signals[symbol] = strategy.generate_signal(symbol, atr_sl, atr_tp)
        except Exception as e:
            logger.error(f"[策略计算] {symbol} 失败: {e}")
            signals[symbol] = {"symbol": symbol, "error": str(e)[:200]}

    # 步骤 4：采集情报
    update_state(True, "4/5 正在采集金融情报")
    intelligence = await collect_intelligence()
    fear_greed = await fetch_fear_greed_index()

    # 步骤 5：AI 分析（带缓存）
    update_state(True, "5/5 正在生成 AI 分析")
    cache_manager = AICacheManager(db)

    # 对每个币种生成 AI 分析（带缓存）
    ai_analyses: Dict[str, Any] = {}
    for symbol, signal in signals.items():
        if "error" not in signal:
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
        "signals": signals,
        "ai_analyses": ai_analyses,
        "intelligence": intelligence,
        "fear_greed": fear_greed,
        "db_size_mb": round(db.get_database_size() / 1024 / 1024, 2),
    }

    # 兼容性：写入 latest_signal.json
    atomic_write_json(LATEST_SIGNAL_FILE, result)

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
        result = asyncio.run(_run_pipeline_async())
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
