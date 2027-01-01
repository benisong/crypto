"""v4 on-demand AI endpoints: per-symbol analysis and program-plan review (not persisted)."""
import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Cookie, HTTPException, Request
from pydantic import BaseModel

import auth
from pipeline.ai_analyst import generate_plan_review

router = APIRouter()


class SymbolAnalyzeRequest(BaseModel):
    symbol: str
    mode: str = "4h"


class PlanReviewRequest(BaseModel):
    mode: str = "4h"
    plan: Dict[str, Any]
    signal: Optional[Dict[str, Any]] = None
    btc_signal: Optional[Dict[str, Any]] = None


def _load_latest(request: Request) -> Dict[str, Any]:
    container = request.app.state.container
    path = getattr(container, "latest_file", None)
    if path is None:
        from pipeline.runner import LATEST_SIGNAL_FILE
        path = LATEST_SIGNAL_FILE
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="暂无信号数据")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取最新信号失败: {exc}")


def _norm_mode(mode: str) -> str:
    m = (mode or "").strip().lower()
    if m not in ("4h", "1h"):
        raise HTTPException(status_code=400, detail="mode 必须为 4h 或 1h")
    return m


@router.post("/api/ai/analyze/symbol")
async def analyze_symbol_ai(
    req: SymbolAnalyzeRequest,
    request: Request,
    session_id: Optional[str] = Cookie(None),
):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    mode = _norm_mode(req.mode)
    doc = _load_latest(request)
    block = (doc.get("strategies") or {}).get(mode) or {}
    signal = (block.get("signals") or {}).get(req.symbol)
    if signal is None:
        raise HTTPException(status_code=404, detail="当前版本没有该币种信号")
    if signal.get("error"):
        raise HTTPException(status_code=400, detail=str(signal.get("error")))
    container = request.app.state.container
    result = await container.ai_provider.analyze_symbol(
        req.symbol, mode, doc.get("intelligence") or {}, doc.get("fear_greed") or {}, signal
    )
    result = result or {}
    coins = result.get("coins") or {}
    text = coins.get(req.symbol) or result.get("macro_and_fed") or ""
    return {
        "symbol": req.symbol,
        "mode": mode,
        "version": doc.get("version"),
        "text": text,
        "analysis": result,
    }


@router.post("/api/plans/ai-review")
async def plan_ai_review(
    req: PlanReviewRequest,
    request: Request,
    session_id: Optional[str] = Cookie(None),
):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    mode = _norm_mode(req.mode)
    best = (req.plan or {}).get("best")
    if not best or not best.get("symbol"):
        raise HTTPException(status_code=400, detail="本次测算没有可执行的程序建议")
    symbol = str(best["symbol"])
    doc = _load_latest(request)
    strategies = doc.get("strategies") or {}
    other = "1h" if mode == "4h" else "4h"

    target_signals: Dict[str, Optional[Dict[str, Any]]] = {}
    cur = req.signal if isinstance(req.signal, dict) and req.signal.get("symbol") == symbol else None
    if cur is None:
        cur = ((strategies.get(mode) or {}).get("signals") or {}).get(symbol)
    target_signals[mode] = cur
    target_signals[other] = ((strategies.get(other) or {}).get("signals") or {}).get(symbol)

    btc_signals: Optional[Dict[str, Optional[Dict[str, Any]]]] = None
    if symbol != "BTC/USDT":
        btc_signals = {}
        bcur = req.btc_signal if isinstance(req.btc_signal, dict) and req.btc_signal.get("symbol") == "BTC/USDT" else None
        if bcur is None:
            bcur = ((strategies.get(mode) or {}).get("signals") or {}).get("BTC/USDT")
        btc_signals[mode] = bcur
        btc_signals[other] = ((strategies.get(other) or {}).get("signals") or {}).get("BTC/USDT")

    result = await generate_plan_review(
        mode,
        req.plan,
        target_signals,
        btc_signals,
        doc.get("intelligence") or {},
        doc.get("fear_greed") or {},
    )
    return {
        "symbol": symbol,
        "mode": mode,
        "version": doc.get("version"),
        "review": result,
    }
