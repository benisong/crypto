"""v4 plans router: quick refresh compute, saved plan query, backtest."""
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Cookie, HTTPException, Request
from pydantic import BaseModel

import auth
from app.domain.services.quick_refresh_service import RefreshError, RefreshTimeout

router = APIRouter()


class V4PlanRequest(BaseModel):
    balance: float
    leverage: float
    margin_pct: float = 0.0
    strategy: str = "4h"


class BacktestRequest(BaseModel):
    symbol: Optional[str] = None


@router.post("/api/plans/compute")
async def compute_plan_v4(req: V4PlanRequest, request: Request, session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    if not (req.balance > 0 and req.leverage > 0) or req.leverage > 200 or req.margin_pct < 0:
        raise HTTPException(status_code=400, detail="余额/杠杆/单笔占比不合法")
    mode = req.strategy.strip().lower()
    if mode not in ("4h", "1h"):
        raise HTTPException(status_code=400, detail="strategy 必须为 4h 或 1h")
    container = request.app.state.container
    try:
        return await container.quick_refresh_service.refresh_and_plan(
            mode, req.balance, req.leverage, req.margin_pct
        )
    except RefreshTimeout as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except RefreshError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"快速刷新失败: {exc}")


@router.get("/api/plans")
async def list_plans_v4(
    request: Request,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    session_id: Optional[str] = Cookie(None),
):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    utc8 = timezone(timedelta(hours=8))
    today = datetime.now(utc8).strftime("%Y-%m-%d")
    start_date = start_date or today
    end_date = end_date or today
    for value in (start_date, end_date):
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="日期格式必须为 YYYY-MM-DD")
    if start_date > end_date:
        raise HTTPException(status_code=400, detail="start_date 不能晚于 end_date")
    container = request.app.state.container
    plans = container.backtest_service.list_saved_plans(start_date, end_date)
    return {"plans": plans}


@router.post("/api/plans/{plan_id}/backtest")
async def backtest_plan_v4(
    plan_id: int,
    request: Request,
    body: Optional[BacktestRequest] = None,
    session_id: Optional[str] = Cookie(None),
):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    container = request.app.state.container
    symbol = body.symbol if body else None
    try:
        return container.backtest_service.backtest(plan_id, symbol)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"回测失败: {exc}")
