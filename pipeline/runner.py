"""
流水线编排、并发控制与历史留痕
"""
import asyncio
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from pipeline.ai_analyst import generate_briefing
from pipeline.collectors import run_collection
from pipeline.math_engine import generate_signal
from storage import DATA_DIR, get_config_value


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
    temp_path = filepath.with_suffix(filepath.suffix + ".tmp")
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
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
    # 步骤 1：采集
    update_state(True, "1/3 正在采集盘面与四维金融情报")
    collection = await run_collection()

    # 步骤 2：数学模型
    update_state(True, "2/3 正在计算四维量化评分与风险位")
    atr_sl = float(get_config_value("atr_sl_multiplier", 1.5))
    atr_tp = float(get_config_value("atr_tp_multiplier", 3.0))
    max_funding = float(get_config_value("max_funding_rate_pct", 0.05))

    signals: Dict[str, Any] = {}
    for symbol, market_data in collection["market_data"].items():
        market_data["collected_at"] = collection["collected_at"]
        signals[symbol] = generate_signal(
            symbol, market_data, atr_sl, atr_tp, max_funding
        )

    # 步骤 3：AI 简报
    update_state(True, "3/3 正在生成 AI 投研简报")
    briefing = await generate_briefing(
        collection["intelligence"], collection["fear_greed_index"], signals
    )

    version = get_next_version()
    result = {
        "version": version,
        "generated_at": _now_iso(),
        "signals": signals,
        "briefing": briefing,
        "intelligence": collection["intelligence"],
        "fear_greed": collection["fear_greed_index"],
    }

    atomic_write_json(LATEST_SIGNAL_FILE, result)

    append_history({
        "version": version,
        "generated_at": result["generated_at"],
        "signals_summary": {
            symbol: {
                "status": sig.get("status", "error"),
                "score": sig.get("total_score", 0),
                **({"error": sig["error"]} if "error" in sig else {}),
            }
            for symbol, sig in signals.items()
        },
        "sentiment": briefing.get("market_sentiment_label"),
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
