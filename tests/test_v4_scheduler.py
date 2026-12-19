import time

from app.domain.services.coordinator import PipelineCoordinator
from app.scheduler.scheduler import SchedulerService


class Dummy:
    pass


def test_scheduler_job_times():
    svc = SchedulerService(Dummy(), Dummy(), Dummy(), Dummy())
    scheduler = svc.start()
    try:
        hourly = scheduler.get_job("hourly_pipeline")
        daily = scheduler.get_job("1d_aggregation")
        morning = scheduler.get_job("morning_report")
        assert hourly is not None and daily is not None and morning is not None
        from datetime import timezone
        assert "minute='1'" in str(hourly.trigger) and hourly.trigger.timezone == timezone.utc
        assert "hour='0'" in str(daily.trigger) and "minute='0'" in str(daily.trigger)
        assert "hour='0'" in str(morning.trigger) and "minute='15'" in str(morning.trigger)
    finally:
        svc.shutdown()


def test_scheduler_hourly_and_1d_retry_once(monkeypatch):
    class Coord:
        def try_start(self, reason):
            return False, "busy", None
        def try_acquire_maintenance(self):
            return False
    svc = SchedulerService(Coord(), Dummy(), Dummy(), Dummy())
    scheduled = []
    monkeypatch.setattr(svc, "_schedule_retry", lambda job_id, func, args=(): scheduled.append((job_id, args)))
    svc._run_hourly(0)
    assert scheduled == [("hourly_pipeline_retry", (1,))]
    svc._run_hourly(1)
    assert len(scheduled) == 1
    svc._run_1d(0)
    assert scheduled[-1] == ("1d_aggregation_retry", (1,))
    svc._run_1d(1)
    assert len(scheduled) == 2


def test_coordinator_quick_wait_timeout():
    coord = PipelineCoordinator()
    ok, why, owner = coord.try_start("test")
    assert ok
    start = time.time()
    assert coord.wait_until_idle(timeout=0.1) is False
    assert time.time() - start >= 0.05
    coord.finish(owner)
    assert coord.wait_until_idle(timeout=0.1) is True
    assert coord.try_acquire_maintenance() is True
    assert coord.try_start("x")[0] is False
    coord.release_maintenance()
