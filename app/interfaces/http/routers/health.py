"""Health endpoint including active engine."""
from datetime import datetime, timezone

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/health")
async def health_v4(request: Request):
    return {
        "status": "healthy",
        "time": datetime.now(timezone.utc).isoformat(),
        "active_engine": getattr(request.app.state, "active_engine", "v4"),
    }
