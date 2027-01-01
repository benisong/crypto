import json
import time
from datetime import datetime, timezone

from app.domain.services.coordinator import PipelineCoordinator
from app.scheduler.scheduler import SchedulerService


class Dummy:
    pass


def test_scheduler_job_times():
    svc = SchedulerService(Dummy(), Dummy(), Dummy(), Dummy())
    scheduler = svc.start()
    try:
        hourly = scheduler.get_job("hourly_pipeline")
        half_hour = scheduler.get_job("half_hour")
        daily = scheduler.get_job("1d_aggregation")
        morning = scheduler.get_job("morning_report")
        assert hourly is not None and half_hour is not None and daily is not None and morning is not None
        assert "minute='1'" in str(hourly.trigger) and hourly.trigger.timezone == timezone.utc
        assert "minute='31'" in str(half_hour.trigger) and half_hour.trigger.timezone == timezone.utc
        assert "hour='0'" in str(daily.trigger) and "minute='0'" in str(daily.trigger)
        assert "hour='0'" in str(morning.trigger) and "minute='15'" in str(morning.trigger)
    finally:
        svc.shutdown()


def test_half_hour_even_refreshes_google_b(monkeypatch):
    import pipeline.collectors as collectors
    calls = []

    async def fake_fetch(group, now=None):
        calls.append(group)
        return 2

    monkeypatch.setattr(collectors, "fetch_google_group", fake_fetch)
    svc = SchedulerService(Dummy(), Dummy(), Dummy(), Dummy())
    svc._run_half_hour(now=datetime(2027, 1, 1, 2, 31, tzinfo=timezone.utc))
    assert calls == ["B"]


def test_half_hour_odd_fetches_news_fulltext(tmp_path):
    latest = tmp_path / "latest_signal.json"
    latest.write_text(json.dumps({"intelligence": {"fed_macro": []}}), encoding="utf-8")

    class News:
        def __init__(self):
            self.results = []

        async def fetch_for_result(self, result):
            self.results.append(result)

    news = News()
    svc = SchedulerService(Dummy(), Dummy(), Dummy(), Dummy(), news_fetcher=news, latest_file=latest)
    svc._run_half_hour(now=datetime(2027, 1, 1, 3, 31, tzinfo=timezone.utc))
    assert len(news.results) == 1


def test_hourly_pipeline_does_not_fetch_news():
    class Coord:
        def try_start(self, reason):
            return True, "ok", "owner"

        def finish(self, owner):
            pass

    class Pipe:
        async def run(self, reason, owner=None):
            return {"intelligence": {}}

    class News:
        def __init__(self):
            self.called = False

        async def fetch_for_result(self, result):
            self.called = True

    news = News()
    svc = SchedulerService(Coord(), Pipe(), Dummy(), Dummy(), news_fetcher=news)
    svc._run_hourly()
    for _ in range(100):
        if news.called:
            break
        time.sleep(0.02)
    assert news.called is False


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
