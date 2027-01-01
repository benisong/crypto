"""v4 scheduler: hourly pipeline HH:01, half-hour Google/全文任务 HH:31, 1D aggregation 00:00, morning report 00:15."""
import asyncio
import json
import logging
import threading
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

logger = logging.getLogger(__name__)
RETRY_DELAY_SECONDS = 600


class SchedulerService:
    def __init__(self, coordinator, pipeline_service, maintenance_service, morning_service, trade_monitor=None, news_fetcher=None, latest_file=None):
        self.coordinator = coordinator
        self.pipeline_service = pipeline_service
        self.maintenance_service = maintenance_service
        self.morning_service = morning_service
        self.trade_monitor = trade_monitor
        self.news_fetcher = news_fetcher
        self.latest_file = latest_file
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
            self._run_half_hour, CronTrigger(minute=31, timezone=timezone.utc), id="half_hour",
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

        threading.Thread(target=worker, name="hourly-pipeline", daemon=True).start()

    def _load_latest_signal(self):
        path = self.latest_file
        if path is None:
            from pipeline.runner import LATEST_SIGNAL_FILE
            path = LATEST_SIGNAL_FILE
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            logger.info("[半小时任务] 尚无最新信号文件，跳过全文抓取")
        except Exception as exc:
            logger.error(f"[半小时任务] 读取最新信号失败: {exc}")
        return {}

    def _run_half_hour(self, now=None):
        """:31 任务：偶数小时抓 Google RSS B 批，奇数小时做新闻全文抓取（各每 2 小时一次）。"""
        now_utc = now or datetime.now(timezone.utc)
        if now_utc.hour % 2 == 0:
            from pipeline.collectors import fetch_google_group
            try:
                count = asyncio.run(fetch_google_group("B", now=now_utc))
                logger.info(f"[半小时任务] Google RSS B 批刷新完成，{count} 条")
            except Exception as exc:
                logger.error(f"[半小时任务] Google RSS B 批刷新失败: {exc}")
            return
        # 仅奇数小时（每 2 小时一次）抓取新闻全文；手动刷新不抓
        if self.news_fetcher is None:
            return
        try:
            result = self._load_latest_signal()
            if result:
                asyncio.run(self.news_fetcher.fetch_for_result(result))
        except Exception as exc:
            logger.error(f"[新闻全文] 失败: {exc}")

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
