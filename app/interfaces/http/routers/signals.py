"""v4 signals router: refresh + status with AI queue summary."""
import asyncio
import threading
from typing import Optional

from fastapi import APIRouter, Cookie, HTTPException, Request

import auth
from pipeline.runner import read_latest_version

router = APIRouter()


@router.post("/api/signals/refresh", status_code=202)
async def refresh_signals_v4(request: Request, session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    container = request.app.state.container
    ok, why, owner = container.coordinator.try_start("manual")
    if not ok:
        raise HTTPException(status_code=409, detail=why)

    def worker():
        try:
            asyncio.run(container.pipeline_service.run("manual", owner=owner))
        except Exception:
            pass

    threading.Thread(target=worker, daemon=True).start()
    return {"status": "started", "message": "流水线已启动"}


@router.get("/api/signals/status")
async def signal_status_v4(request: Request, session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    container = request.app.state.container
    state = container.coordinator.state
    version = read_latest_version()
    return {
        "is_running": bool(state.get("is_running")),
        "current_step": state.get("current_step") or "",
        "version": version,
        "latest_version": version,
        "last_error": state.get("last_error"),
        "ai_queue": container.ai_queue.summary(),
        "active_engine": request.app.state.active_engine,
    }
