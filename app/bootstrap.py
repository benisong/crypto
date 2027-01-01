"""Application bootstrap: OOD v4 app factory with engine_mode fallback."""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles

from app.config import ENGINE_AUTO, ENGINE_LEGACY, ENGINE_V4, resolve_engine_mode
import storage

logger = logging.getLogger(__name__)

_OVERRIDDEN = {
    ("GET", "/api/admin/config"),
    ("POST", "/api/admin/config"),
    ("POST", "/api/signals/refresh"),
    ("GET", "/api/signals/status"),
    ("POST", "/api/plans/compute"),
    ("GET", "/api/plans"),
    ("POST", "/api/plans/{plan_id}/backtest"),
    ("POST", "/api/trades"),
    ("GET", "/health"),
}


def _legacy_app(include_news: bool):
    from app.legacy import server_v3 as legacy_server

    app = legacy_server.app
    if include_news:
        from app.legacy import news_v3  # noqa: F401  registers routes on legacy app
        app = news_v3.app
    app.state.active_engine = "legacy"
    return app


def _clone_legacy_routes(app: FastAPI):
    from app.legacy import server_v3 as legacy_server

    for route in legacy_server.app.routes:
        if not isinstance(route, APIRoute):
            continue
        methods = [m for m in (route.methods or []) if (m, route.path) not in _OVERRIDDEN]
        if not methods:
            continue
        app.add_api_route(
            route.path,
            route.endpoint,
            methods=methods,
            status_code=route.status_code,
            response_class=route.response_class,
            response_model=route.response_model,
            tags=route.tags,
            summary=route.summary,
            description=route.description,
            include_in_schema=route.include_in_schema,
        )


def _build_v4_app(include_news: bool) -> FastAPI:
    from app.container import AppContainer
    from app.interfaces.http.routers import admin, ai, health, news, plans, signals, trades

    storage.init_storage()
    container = AppContainer()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        container.ai_queue.start()
        container.scheduler.start()
        try:
            yield
        finally:
            container.scheduler.shutdown()
            container.ai_queue.stop()

    app = FastAPI(title="Crypto Signal Backend", version="v4.0", lifespan=lifespan)
    app.state.container = container
    app.state.active_engine = "v4"

    @app.middleware("http")
    async def _no_cache_news_static(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/news/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.include_router(admin.router)
    app.include_router(signals.router)
    app.include_router(plans.router)
    app.include_router(trades.router)
    app.include_router(ai.router)
    app.include_router(health.router)
    if include_news:
        app.include_router(news.router)
        web_dir = Path(__file__).resolve().parent / "interfaces" / "web" / "news"
        app.mount("/news/static", StaticFiles(directory=str(web_dir / "static")), name="news-static")

    _clone_legacy_routes(app)
    return app


def create_app(include_news: bool = False, mode: str = None) -> FastAPI:
    """保留 server:app / news:app 入口的引擎选择入口。"""
    storage.init_storage()
    resolved = resolve_engine_mode(mode)
    if resolved == ENGINE_LEGACY:
        return _legacy_app(include_news)
    if resolved == ENGINE_V4:
        return _build_v4_app(include_news)
    # auto: try v4, fallback to legacy on initialization failure
    try:
        return _build_v4_app(include_news)
    except Exception:
        logger.exception("v4 初始化失败，自动回退 legacy 引擎")
        return _legacy_app(include_news)


def active_engine(app: FastAPI) -> str:
    return getattr(app.state, "active_engine", "legacy")
