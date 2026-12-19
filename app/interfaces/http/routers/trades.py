"""v4 trades router: save trade with embedded system plan atomically."""
from typing import Optional

from fastapi import APIRouter, Cookie, HTTPException, Request
from pydantic import BaseModel

import auth
from app.domain.services.trade_service import PlanNotFoundError, TradeValidationError

router = APIRouter()


class TradeCreateV4(BaseModel):
    plan_id: Optional[int] = None
    symbol: str
    direction: str
    leverage: Optional[float] = None
    note: Optional[str] = None
    open: dict
    plan: Optional[dict] = None
    plan_created_at: Optional[str] = None


@router.post("/api/trades")
async def create_trade_v4(req: TradeCreateV4, request: Request, session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    container = request.app.state.container
    try:
        return container.trade_service.create(req.model_dump())
    except PlanNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except TradeValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"交易保存失败: {exc}")
