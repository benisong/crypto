"""
APScheduler 定时任务：每 2 小时整点后第 1 分钟运行一次
"""
import logging
import threading

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from pipeline.runner import execute_pipeline, try_start


logger = logging.getLogger(__name__)
_scheduler: BackgroundScheduler | None = None


def _scheduled_job():
    ok, why = try_start("scheduled")
    if not ok:
        logger.info(f"[定时任务] 跳过：{why}")
        return

    def _worker():
        try:
            logger.info("[定时任务] 开始执行流水线")
            execute_pipeline(reason="scheduled")
            logger.info("[定时任务] 执行完成")
        except Exception as e:
            logger.error(f"[定时任务] 执行失败: {e}")

    threading.Thread(target=_worker, daemon=True).start()


def start_scheduler() -> BackgroundScheduler:
    global _scheduler
    if _scheduler is not None:
        return _scheduler

    _scheduler = BackgroundScheduler(timezone="UTC")
    _scheduler.add_job(
        _scheduled_job,
        CronTrigger(minute=1, hour="*/2"),
        id="signal_pipeline",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    _scheduler.start()
    logger.info("定时任务已启动：每 2 小时整点后第 1 分钟执行")
    return _scheduler


def shutdown_scheduler():
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
