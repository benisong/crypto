"""Application composition root for v4 (manual dependency injection)."""
from app.adapters.ai_provider import LegacyAIProvider
from app.adapters.clock import SystemClock
from app.adapters.derivatives import CcxtDerivativeProvider
from app.adapters.market_data import CcxtLatestKlineFetcher
from app.adapters.repositories import (
    SqliteAIJobRepository,
    SqliteBacktestRepository,
    SqliteDerivativeRepository,
)
from app.domain.services.ai_queue_service import AIQueueService
from app.domain.services.backtest_service import BacktestService
from app.domain.services.coordinator import PipelineCoordinator
from app.domain.services.derivatives_service import DerivativeService
from app.domain.services.maintenance_service import MaintenanceService
from app.domain.services.morning_report_service import MorningReportService
from app.domain.services.position_planning_service import PositionPlanningService
from app.domain.services.quick_refresh_service import QuickRefreshService
from app.domain.services.signal_pipeline_service import SignalPipelineService
from app.domain.services.trade_monitor_service import TradeMonitorService
from app.domain.services.trade_service import TradeService
from app.scheduler.scheduler import SchedulerService
from pipeline.news_articles import NewsArticleService


class AppContainer:
    def __init__(self):
        from database import DatabaseManager
        from pipeline.runner import DB_PATH, LATEST_SIGNAL_FILE

        self.db = DatabaseManager(DB_PATH)
        self.latest_file = LATEST_SIGNAL_FILE
        self.clock = SystemClock()
        self.coordinator = PipelineCoordinator()

        self.derivative_repo = SqliteDerivativeRepository(self.db)
        self.derivative_provider = CcxtDerivativeProvider(clock=self.clock)
        from storage import load_config as storage_load_config
        self.derivative_service = DerivativeService(
            self.derivative_provider, self.derivative_repo, config_provider=storage_load_config
        )

        self.ai_repo = SqliteAIJobRepository(self.db)
        self.ai_provider = LegacyAIProvider()
        self.ai_queue = AIQueueService(
            self.db, self.ai_repo, self.ai_provider, self.clock, latest_file=LATEST_SIGNAL_FILE
        )

        from storage import get_config_value, load_config as storage_load_config
        self.pipeline_service = SignalPipelineService(
            self.db,
            self.coordinator,
            self.ai_queue,
            self.derivative_service,
            self.clock,
            config_provider=get_config_value,
            previous_signals=None,
        )

        from app.config import get_plan_rules
        self.planner_service = PositionPlanningService(rules_provider=get_plan_rules)
        self.backtest_repo = SqliteBacktestRepository(self.db)
        self.backtest_service = BacktestService(self.db, self.backtest_repo, self.clock)
        self.quick_refresh_service = QuickRefreshService(
            self.db,
            self.coordinator,
            self.planner_service,
            CcxtLatestKlineFetcher(clock=self.clock),
            self.clock,
            config_provider=get_config_value,
            latest_file=LATEST_SIGNAL_FILE,
            derivative_service=self.derivative_service,
        )
        self.trade_service = TradeService(self.db)
        self.trade_monitor = TradeMonitorService(self.db, self.clock)
        self.news_article_service = NewsArticleService(self.db)
        self.maintenance_service = MaintenanceService(self.db, config_provider=get_config_value)
        self.morning_service = MorningReportService(self.db, self.clock, LATEST_SIGNAL_FILE)
        self.scheduler = SchedulerService(
            self.coordinator,
            self.pipeline_service,
            self.maintenance_service,
            self.morning_service,
            trade_monitor=self.trade_monitor,
            news_fetcher=self.news_article_service,
            latest_file=LATEST_SIGNAL_FILE,
        )
