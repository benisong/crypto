"""新闻全文抓取：HTTP + trafilatura，本地缓存 30 天，仅每小时 1H 自动流水线触发。

- Google News 跳转链接先用 googlenewsdecoder 解码成原文 URL
- 正文纯文本保留段落；提取失败记录 status=failed（前端点击直接跳转原文）
- 每轮最多抓 40 条新增（按 link 去重，已抓过的不再重抓）
"""
import asyncio
import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)

MAX_PER_RUN = 40
CONCURRENCY = 5
TIMEOUT = 12.0
MIN_CONTENT_CHARS = 100
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


def url_hash(link: str) -> str:
    return hashlib.sha256(link.strip().encode("utf-8")).hexdigest()[:32]


def _decode_google_news(link: str) -> Optional[str]:
    """Google News 跳转链接 → 原文 URL（失败返回 None）。"""
    try:
        from googlenewsdecoder import gnewsdecoder
        res = gnewsdecoder(link, interval=1)
        if res and res.get("success"):
            return res.get("decoded_url")
    except Exception as exc:
        logger.info(f"[新闻全文] Google 解码失败: {exc}")
    return None


class NewsArticleService:
    def __init__(self, db):
        self.db = db

    def _existing_hashes(self) -> set:
        rows = self.db.conn.execute("SELECT url_hash FROM news_articles").fetchall()
        return {r["url_hash"] for r in rows}

    def list_articles(self, limit: int = 500) -> List[Dict[str, Any]]:
        rows = self.db.conn.execute(
            "SELECT id, link, title FROM news_articles WHERE status = 'ok' ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_article(self, article_id: int) -> Optional[Dict[str, Any]]:
        row = self.db.conn.execute(
            "SELECT * FROM news_articles WHERE id = ?", (int(article_id),)
        ).fetchone()
        return dict(row) if row else None

    async def fetch_for_result(self, result: Dict[str, Any]) -> Dict[str, int]:
        """抓取本次流水线情报里新增的新闻全文（在每小时自动流水线结束后调用）。"""
        intel = result.get("intelligence") or {}
        candidates: List[Tuple[str, Dict[str, Any], str]] = []
        seen = set()
        for category, items in intel.items():
            for it in items or []:
                link = str((it or {}).get("link") or "").strip()
                if not link.startswith(("http://", "https://")):
                    continue
                h = url_hash(link)
                if h in seen:
                    continue
                seen.add(h)
                candidates.append((category, it, h))
        existing = self._existing_hashes()
        todo = [c for c in candidates if c[2] not in existing][:MAX_PER_RUN]
        if not todo:
            return {"candidates": len(candidates), "fetched": 0, "ok": 0, "failed": 0}

        sem = asyncio.Semaphore(CONCURRENCY)
        async with httpx.AsyncClient(
            follow_redirects=True, timeout=TIMEOUT, headers={"User-Agent": UA}
        ) as client:
            results = await asyncio.gather(*[self._fetch_one(client, sem, c) for c in todo])

        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        ok = failed = 0
        for (category, it, h), res in zip(todo, results):
            status = res["status"]
            if status == "ok":
                ok += 1
            else:
                failed += 1
            with self.db.transaction() as conn:
                conn.execute(
                    """INSERT OR IGNORE INTO news_articles
                       (url_hash, link, final_url, title, source_tag, category, published,
                        content_text, fetched_at, status, error)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        h,
                        it.get("link"),
                        res.get("final_url"),
                        it.get("title"),
                        it.get("tag"),
                        category,
                        it.get("published"),
                        res.get("text") or "",
                        now,
                        status,
                        res.get("error"),
                    ),
                )
        logger.info(f"[新闻全文] 新增 {len(todo)} 条：成功 {ok}，失败 {failed}")
        return {"candidates": len(candidates), "fetched": len(todo), "ok": ok, "failed": failed}

    async def _fetch_one(
        self, client: httpx.AsyncClient, sem: asyncio.Semaphore, item
    ) -> Dict[str, Any]:
        category, it, h = item
        link = it.get("link") or ""
        async with sem:
            try:
                target = link
                if "news.google.com" in link:
                    target = await asyncio.to_thread(_decode_google_news, link)
                    if not target:
                        return {
                            "status": "failed",
                            "error": "Google News 链接解码失败",
                            "final_url": None,
                            "text": "",
                        }
                resp = await client.get(target)
                if resp.status_code >= 400:
                    return {
                        "status": "failed",
                        "error": f"HTTP {resp.status_code}",
                        "final_url": str(resp.url),
                        "text": "",
                    }
                import trafilatura
                # 传 bytes 让 trafilatura 自行检测编码（GBK 等站点不乱码）
                text = trafilatura.extract(
                    resp.content, include_comments=False, include_tables=False
                ) or ""
                text = text.strip()
                if len(text) < MIN_CONTENT_CHARS:
                    return {
                        "status": "failed",
                        "error": "未提取到正文",
                        "final_url": str(resp.url),
                        "text": "",
                    }
                return {"status": "ok", "error": None, "final_url": str(resp.url), "text": text}
            except Exception as exc:
                return {
                    "status": "failed",
                    "error": str(exc)[:200],
                    "final_url": None,
                    "text": "",
                }
