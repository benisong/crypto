"""Google RSS 错峰抓取（A/B 批 + 缓存）测试，不联网。"""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pipeline.collectors as collectors


CUSTOM = [
    {"url": "https://news.google.com/rss/search?q=crypto", "tag": "[CUSTOM]"},
    {"url": "https://news.google.com/rss/search?q=btc", "tag": "[CUSTOM]"},
    {"url": "https://www.blocktempo.com/feed/", "tag": "[CUSTOM]"},
]


def _feed_fake(requests, google_items=None):
    async def fake(url, tag, timeout=10, max_age_hours=4):
        requests.append(url)
        if "news.google.com" in url:
            return list(google_items or [{"title": f"G:{url}", "link": url, "tag": tag}])
        return [{"title": f"R:{url}", "link": url, "tag": tag}]
    return fake


def _count_google_items(intel):
    n = 0
    for items in intel.values():
        n += sum(1 for it in items if "news.google.com" in str(it.get("link") or ""))
    return n


def _setup(monkeypatch, tmp_path, google_items=None):
    requests = []
    monkeypatch.setattr(collectors, "fetch_rss_feed", _feed_fake(requests, google_items))
    monkeypatch.setattr(collectors, "GOOGLE_RSS_CACHE_FILE", tmp_path / "google_rss_cache.json")
    monkeypatch.setattr(
        collectors, "get_config_value",
        lambda key, default=None: CUSTOM if key == "custom_rss_feeds" else default,
    )
    return requests


def test_even_hour_pipeline_refreshes_group_a_only(monkeypatch, tmp_path):
    requests = _setup(monkeypatch, tmp_path)
    now = datetime(2027, 1, 1, 2, 1, tzinfo=timezone.utc)
    asyncio.run(collectors.collect_intelligence(now=now))
    google_reqs = [u for u in requests if "news.google.com" in u]
    assert len(google_reqs) == 2
    cache = collectors._load_google_cache()
    assert len(cache["feeds"]) == 2
    # 非 Google 源仍然每次都抓
    assert "https://www.blocktempo.com/feed/" in requests


def test_b_group_job_fills_group_b(monkeypatch, tmp_path):
    requests = _setup(monkeypatch, tmp_path)
    now = datetime(2027, 1, 1, 2, 1, tzinfo=timezone.utc)
    asyncio.run(collectors.fetch_google_group("B", now=now))
    google_reqs = [u for u in requests if "news.google.com" in u]
    assert len(google_reqs) == 3
    cache = collectors._load_google_cache()
    assert len(cache["feeds"]) == 3


def test_odd_hour_no_google_request_and_uses_cache(monkeypatch, tmp_path):
    requests = _setup(monkeypatch, tmp_path)
    even = datetime(2027, 1, 1, 0, 1, tzinfo=timezone.utc)
    asyncio.run(collectors.collect_intelligence(now=even))  # A
    asyncio.run(collectors.fetch_google_group("B", now=even))  # B
    requests.clear()
    odd = datetime(2027, 1, 1, 1, 1, tzinfo=timezone.utc)
    intel = asyncio.run(collectors.collect_intelligence(now=odd))
    assert not [u for u in requests if "news.google.com" in u]
    assert _count_google_items(intel) == 5
    assert "https://www.blocktempo.com/feed/" in requests


def test_cached_google_items_age_filtered(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)
    now = datetime(2027, 1, 1, 1, 1, tzinfo=timezone.utc)
    google = [s for s in collectors._feed_sources() if s["group"]]
    url = google[0]["url"]
    old = (now - timedelta(hours=10)).replace(tzinfo=None).isoformat()
    fresh = (now - timedelta(hours=1)).replace(tzinfo=None).isoformat()
    cache = {"feeds": {url: {
        "category": google[0]["category"], "tag": google[0]["tag"],
        "max_age_hours": google[0]["max_age_hours"], "fetched_at": now.isoformat(),
        "items": [
            {"title": "old", "link": url, "tag": "[x]", "published": old},
            {"title": "fresh", "link": url, "tag": "[x]", "published": fresh},
        ],
    }}}
    monkeypatch.setattr(collectors, "_load_google_cache", lambda: json.loads(json.dumps(cache)))
    monkeypatch.setattr(collectors, "fetch_google_group", _async_noop)
    intel = asyncio.run(collectors.collect_intelligence(now=now))
    titles = [it["title"] for items in intel.values() for it in items]
    assert "fresh" in titles and "old" not in titles


async def _async_noop(group, now=None):
    return 0


def test_failed_fetch_keeps_previous_cache(monkeypatch, tmp_path):
    requests = []
    items = [{"title": "G-ok", "link": "https://news.google.com/rss/search?q=1", "tag": "[x]"}]
    monkeypatch.setattr(collectors, "fetch_rss_feed", _feed_fake(requests, items))
    monkeypatch.setattr(collectors, "GOOGLE_RSS_CACHE_FILE", tmp_path / "google_rss_cache.json")
    monkeypatch.setattr(
        collectors, "get_config_value",
        lambda key, default=None: CUSTOM if key == "custom_rss_feeds" else default,
    )
    now = datetime(2027, 1, 1, 2, 31, tzinfo=timezone.utc)
    asyncio.run(collectors.fetch_google_group("B", now=now))
    before = collectors._load_google_cache()
    assert len(before["feeds"]) == 3

    async def failing(url, tag, timeout=10, max_age_hours=4):
        return []

    monkeypatch.setattr(collectors, "fetch_rss_feed", failing)
    asyncio.run(collectors.fetch_google_group("B", now=now))
    after = collectors._load_google_cache()
    assert set(after["feeds"].keys()) == set(before["feeds"].keys())
