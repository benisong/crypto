"""v4 news router serving modular HTML/CSS/JS."""
import json
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Cookie, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

import auth
from pipeline.runner import HISTORY_FILE

router = APIRouter()
NEWS_DIR = Path(__file__).resolve().parents[2] / "web" / "news"


@router.get("/news", response_class=HTMLResponse)
async def news_page_v4(request: Request, session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        next_path = request.url.path
        if request.url.query:
            next_path += "?" + request.url.query
        return RedirectResponse("/manage-panel?next=" + quote(next_path, safe="/"), status_code=303)
    return HTMLResponse(
        (NEWS_DIR / "news.html").read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/news/history")
async def news_history_v4(session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    if not HISTORY_FILE.exists():
        return {"history": []}
    entries = []
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except Exception:
                continue
    return {"history": entries}


@router.get("/api/news/articles")
async def list_news_articles_v4(request: Request, session_id: Optional[str] = Cookie(None)):
    """已抓取全文的新闻索引（link → id），供前端判断点击是否弹窗。"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    container = request.app.state.container
    return {"articles": container.news_article_service.list_articles()}


@router.get("/api/news/articles/{article_id}")
async def get_news_article_v4(article_id: int, request: Request, session_id: Optional[str] = Cookie(None)):
    """单篇新闻本地全文。"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    container = request.app.state.container
    article = container.news_article_service.get_article(article_id)
    if not article:
        raise HTTPException(status_code=404, detail="文章不存在")
    return article
