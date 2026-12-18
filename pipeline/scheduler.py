"""
APScheduler 定时任务：
- 每 2 小时整点后第 1 分钟：30m K线采集
- 每日 UTC 00:00：1D 聚合
- 每日 UTC 00:05：早报生成
"""
import asyncio
import logging
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from database import DatabaseManager
from pipeline.runner import (
    DB_PATH,
    LATEST_SIGNAL_FILE,
    execute_pipeline,
    pipeline_state,
    release_maintenance,
    try_acquire_maintenance,
    try_start,
)
from pipeline.ai_cache_manager import AICacheManager
from storage import get_config_value


logger = logging.getLogger(__name__)
_scheduler: BackgroundScheduler | None = None
RETRY_DELAY_SECONDS = 600


def _schedule_retry(job_id: str, func, args=()):
    """一次性延迟任务：最多重试一次，避免无限排队。"""
    run_date = datetime.now(timezone.utc) + timedelta(seconds=RETRY_DELAY_SECONDS)
    if _scheduler is not None:
        _scheduler.add_job(
            func,
            "date",
            run_date=run_date,
            args=list(args),
            id=job_id,
            replace_existing=True,
            max_instances=1,
            misfire_grace_time=RETRY_DELAY_SECONDS,
        )
    else:
        timer = threading.Timer(RETRY_DELAY_SECONDS, lambda: func(*args))
        timer.daemon = True
        timer.start()


def _scheduled_30m_collection():
    """每 2 小时：30m 增量采集"""
    ok, why = try_start("scheduled")
    if not ok:
        logger.info(f"[定时任务 30m] 跳过：{why}")
        return
    owner = pipeline_state.get("owner")

    def _worker():
        try:
            logger.info("[定时任务 30m] 开始执行")
            execute_pipeline(reason="scheduled", owner=owner)
            logger.info("[定时任务 30m] 执行完成")
        except Exception as e:
            logger.error(f"[定时任务 30m] 失败: {e}")

    threading.Thread(target=_worker, daemon=True).start()


def _scheduled_1d_aggregation(attempt: int = 0):
    """每日 00:00：聚合 1D K线（与流水线互斥，最多延迟 10 分钟重试一次）"""
    if not try_acquire_maintenance():
        if attempt == 0:
            logger.info("[定时任务 1D] 流水线正在运行，10 分钟后重试一次")
            _schedule_retry("1d_aggregation_retry", _scheduled_1d_aggregation, args=(1,))
        else:
            logger.info("[定时任务 1D] 重试仍与流水线冲突，跳过本次")
        return

    try:
        logger.info("[定时任务 1D] 开始聚合")
        db = DatabaseManager(DB_PATH)

        # 从 30m 表聚合昨日数据到 1D 表
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        start_of_day = int(
            yesterday.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            * 1000
        )
        end_of_day = int(
            yesterday.replace(hour=23, minute=59, second=59, microsecond=999999).timestamp()
            * 1000
        )

        symbols = get_config_value("symbols", ["BTC/USDT", "ETH/USDT", "SOL/USDT"])

        for symbol in symbols:
            klines_30m = db.get_klines_30m(symbol, start_of_day, end_of_day)

            if klines_30m:
                daily_open = klines_30m[-1]["open"]  # 最早的开盘价
                daily_high = max(k["high"] for k in klines_30m)
                daily_low = min(k["low"] for k in klines_30m)
                daily_close = klines_30m[0]["close"]  # 最晚的收盘价
                daily_volume = sum(k["volume"] for k in klines_30m)

                db.upsert_klines_1d(
                    symbol,
                    [
                        [
                            start_of_day,
                            daily_open,
                            daily_high,
                            daily_low,
                            daily_close,
                            daily_volume,
                        ]
                    ],
                )
                logger.info(f"[定时任务 1D] {symbol} 聚合完成")

        logger.info("[定时任务 1D] 全部完成")
    except Exception as e:
        logger.error(f"[定时任务 1D] 失败: {e}")
    finally:
        release_maintenance()


def _scheduled_morning_report(attempt: int = 0):
    """每日 00:05：生成早报（走流水线并发锁，最多延迟 10 分钟重试一次）"""
    ok, why = try_start("morning_report")
    if not ok:
        if attempt == 0:
            logger.info(f"[定时任务 早报] 启动被占用（{why}），10 分钟后重试一次")
            _schedule_retry("morning_report_retry", _scheduled_morning_report, args=(1,))
        else:
            logger.info(f"[定时任务 早报] 重试仍被占用（{why}），跳过本次")
        return
    owner = pipeline_state.get("owner")

    def _worker():
        try:
            logger.info("[定时任务 早报] 开始生成")

            result = execute_pipeline(reason="morning_report", owner=owner)

            db = DatabaseManager(DB_PATH)
            cache_manager = AICacheManager(db)

            report = asyncio.run(
                cache_manager.generate_morning_report(
                    result["intelligence"], result["fear_greed"], result["signals"]
                )
            )

            logger.info(f"[定时任务 早报] 生成完成: {report['report_date']}")
        except Exception as e:
            logger.error(f"[定时任务 早报] 失败: {e}")

    threading.Thread(target=_worker, daemon=True).start()


def _startup_catch_up():
    """进程启动后补跑一次：避免重启后页面长时间展示旧数据"""
    try:
        if "pytest" in sys.modules:
            return
        age_min = 1e9
        if LATEST_SIGNAL_FILE.exists():
            age_min = (time.time() - LATEST_SIGNAL_FILE.stat().st_mtime) / 60.0
        if age_min < 30:
            logger.info(f"[启动补跑] 最新信号 {age_min:.0f} 分钟前，跳过")
            return
        logger.info(f"[启动补跑] 最新信号 {age_min:.0f} 分钟前，执行一次流水线")
        _scheduled_30m_collection()
    except Exception as e:
        logger.error(f"[启动补跑] 失败: {e}")


def start_scheduler() -> BackgroundScheduler:
    global _scheduler
    if _scheduler is not None:
        return _scheduler

    _scheduler = BackgroundScheduler(timezone="UTC")

    _scheduler.add_job(
        _startup_catch_up,
        "date",
        run_date=datetime.now(timezone.utc) + timedelta(seconds=15),
        id="startup_catch_up",
        replace_existing=True,
        max_instances=1,
    )

    _scheduler.add_job(
        _scheduled_30m_collection,
        CronTrigger(minute=1, hour="*/2"),
        id="30m_collection",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    _scheduler.add_job(
        _scheduled_1d_aggregation,
        CronTrigger(hour=0, minute=0),
        id="1d_aggregation",
        replace_existing=True,
        max_instances=1,
    )

    _scheduler.add_job(
        _scheduled_morning_report,
        CronTrigger(hour=0, minute=5),
        id="morning_report",
        replace_existing=True,
        max_instances=1,
    )

    _scheduler.start()
    logger.info(
        "定时任务已启动：30m 采集 (每 2 小时)，1D 聚合 (每日 00:00)，早报 (每日 00:05)"
    )
    return _scheduler


def shutdown_scheduler():
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
