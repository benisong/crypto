"""新闻全文抓取（去重、失败记录、上限、30 天清理）测试，不联网。"""
import asyncio

from database import DatabaseManager
from pipeline.news_articles import MAX_PER_RUN, NewsArticleService


class _StubService(NewsArticleService):
    async def _fetch_one(self, client, sem, item):
        category, it, h = item
        if "fail" in it["link"]:
            return {"status": "failed", "error": "mock fail", "final_url": None, "text": ""}
        return {"status": "ok", "error": None, "final_url": it["link"], "text": "正文段落" * 50}


def _intel(n, fail_every=0):
    items = []
    for i in range(n):
        link = f"https://example.com/{'fail' if fail_every and i % fail_every == 0 else 'ok'}/{i}"
        items.append({"title": f"T{i}", "link": link, "tag": "[x]", "published": "2026-12-21T00:00:00"})
    return {"intelligence": {"fed_macro": items}}


def test_fetch_dedup_and_status(tmp_path):
    db = DatabaseManager(tmp_path / "n1.db")
    svc = _StubService(db)
    out = asyncio.run(svc.fetch_for_result(_intel(4, fail_every=4)))
    assert out["fetched"] == 4 and out["ok"] == 3 and out["failed"] == 1
    # 同批再次抓取：全部已存在，跳过
    out2 = asyncio.run(svc.fetch_for_result(_intel(4, fail_every=4)))
    assert out2["fetched"] == 0
    rows = db.conn.execute("SELECT status, content_text FROM news_articles").fetchall()
    assert sorted(r["status"] for r in rows) == ["failed", "ok", "ok", "ok"]
    assert sum(1 for r in rows if r["status"] == "ok" and r["content_text"]) == 3


def test_per_run_cap(tmp_path):
    db = DatabaseManager(tmp_path / "n2.db")
    svc = _StubService(db)
    out = asyncio.run(svc.fetch_for_result(_intel(MAX_PER_RUN + 3)))
    assert out["fetched"] == MAX_PER_RUN


def test_list_and_get_article(tmp_path):
    db = DatabaseManager(tmp_path / "n3.db")
    svc = _StubService(db)
    asyncio.run(svc.fetch_for_result(_intel(2)))
    items = svc.list_articles()
    assert len(items) == 2
    one = svc.get_article(items[0]["id"])
    assert one and one["content_text"] and one["status"] == "ok"
    assert svc.get_article(99999) is None


def test_cleanup_removes_articles_older_than_30_days(tmp_path):
    db = DatabaseManager(tmp_path / "n4.db")
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO news_articles (url_hash, link, fetched_at, status)
               VALUES ('old', 'https://old', '2020-01-01T00:00:00Z', 'ok')"""
        )
    db.cleanup_expired_data()
    assert db.conn.execute("SELECT COUNT(*) FROM news_articles").fetchone()[0] == 0
