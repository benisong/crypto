"""v4 scheduler: hourly pipeline HH:01, 1D aggregation 00:00, morning report 00:15."""
import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

logger = logging.getLogger(__name__)
RETRY_DELAY_SECONDS = 600


class SchedulerService:
    def __init__(self, coordinator, pipeline_service, maintenance_service, morning_service, trade_monitor=None, news_fetcher=None):
        self.coordinator = coordinator
        self.pipeline_service = pipeline_service
        self.maintenance_service = maintenance_service
        self.morning_service = morning_service
        self.trade_monitor = trade_monitor
        self.news_fetcher = news_fetcher
        self._scheduler = None

    def start(self):
        if self._scheduler is not None:
            return self._scheduler
        scheduler = BackgroundScheduler(timezone="UTC")
        scheduler.add_job(
            self._run_hourly, CronTrigger(minute=1, timezone=timezone.utc), id="hourly_pipeline",
            replace_existing=True, max_instances=1, coalesce=True,
        )
        scheduler.add_job(
            self._run_1d, CronTrigger(hour=0, minute=0, timezone=timezone.utc), id="1d_aggregation",
            replace_existing=True, max_instances=1,
        )
        scheduler.add_job(
            self._run_morning, CronTrigger(hour=0, minute=15, timezone=timezone.utc), id="morning_report",
            replace_existing=True, max_instances=1,
        )
        scheduler.start()
        self._scheduler = scheduler
        return scheduler

    def shutdown(self):
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None

    def _schedule_retry(self, job_id, func, args=()):
        if self._scheduler is None:
            return
        self._scheduler.add_job(
            func,
            "date",
            run_date=datetime.now(timezone.utc) + timedelta(seconds=RETRY_DELAY_SECONDS),
            args=list(args),
            id=job_id,
            replace_existing=True,
            max_instances=1,
            misfire_grace_time=RETRY_DELAY_SECONDS,
        )

    def _run_hourly(self, attempt: int = 0):
        ok, why, owner = self.coordinator.try_start("scheduled")
        if not ok:
            if attempt == 0:
                logger.info(f"[小时任务] 启动被占用（{why}），10 分钟后重试一次")
                self._schedule_retry("hourly_pipeline_retry", self._run_hourly, args=(1,))
            else:
                logger.info(f"[小时任务] 重试仍被占用（{why}），跳过本次")
            return

        def worker():
            try:
                result = asyncio.run(self.pipeline_service.run("scheduled", owner=owner))
            except Exception as exc:
                logger.error(f"[小时任务] 失败: {exc}")
                return
            # 每小时 1H 自动流水线结束后，自动试算已下单记录（触及止盈/止损则自动平仓）
            if self.trade_monitor is not None:
                try:
                    self.trade_monitor.check_open_trades()
                except Exception as exc:
                    logger.error(f"[交易试算] 失败: {exc}")
            # 仅每小时自动流水线抓取新闻全文；手动刷新不抓
            if self.news_fetcher is not None:
                try:
                    asyncio.run(self.news_fetcher.fetch_for_result(result or {}))
                except Exception as exc:
                    logger.error(f"[新闻全文] 失败: {exc}")

        threading.Thread(target=worker, name="hourly-pipeline", daemon=True).start()

    def _run_1d(self, attempt: int = 0):
        if not self.coordinator.try_acquire_maintenance():
            if attempt == 0:
                logger.info("[1D 聚合] 流水线占用中，10 分钟后重试一次")
                self._schedule_retry("1d_aggregation_retry", self._run_1d, args=(1,))
            else:
                logger.info("[1D 聚合] 重试仍被占用，跳过本次")
            return
        try:
            self.maintenance_service.aggregate_daily()
        except Exception as exc:
            logger.error(f"[1D 聚合] 失败: {exc}")
        finally:
            self.coordinator.release_maintenance()

    def _run_morning(self):
        try:
            self.morning_service.generate()
        except Exception as exc:
            logger.error(f"[早报] 失败: {exc}")
