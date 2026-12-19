"""
FastAPI 网关
"""
import json
import logging
import math
import os
import re
import threading
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import Cookie, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel

import auth
import storage
from netutil import make_async_client
from pipeline.position_planner import DEFAULT_RULES, merge_rules
from pipeline.runner import (
    LATEST_SIGNAL_FILE,
    execute_pipeline,
    pipeline_state,
    read_latest_version,
    try_start,
)
from pipeline.scheduler import shutdown_scheduler, start_scheduler


# 初始化存储
storage.init_storage()

LOG_FILE = storage.DATA_DIR / "app.log"

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        RotatingFileHandler(
            str(LOG_FILE),
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        ),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    start_scheduler()
    try:
        yield
    finally:
        shutdown_scheduler()


app = FastAPI(title="Crypto Signal Backend", version="v3.0sp", lifespan=lifespan)


# ============ 请求模型 ============

class ConfigUpdateRequest(BaseModel):
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    llm_model: Optional[str] = None
    enable_ai: Optional[bool] = None
    symbols: Optional[list[str]] = None
    atr_sl_multiplier: Optional[float] = None
    atr_tp_multiplier: Optional[float] = None
    max_funding_rate_pct: Optional[float] = None
    custom_rss_feeds: Optional[list[dict]] = None
    market_fallback_exchanges: Optional[list[str]] = None
    plan_rules: Optional[dict] = None


class TestLLMRequest(BaseModel):
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None


ADMIN_CONFIG_FIELDS = (
    "llm_base_url",
    "llm_model",
    "enable_ai",
    "symbols",
    "atr_sl_multiplier",
    "atr_tp_multiplier",
    "max_funding_rate_pct",
    "custom_rss_feeds",
    "market_fallback_exchanges",
    "plan_rules",
)


def serialize_admin_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """管理接口返回的安全配置字段（不含 TOTP/session 密钥）"""
    result: Dict[str, Any] = {
        key: config.get(key) for key in ADMIN_CONFIG_FIELDS if key != "plan_rules"
    }
    api_key = config.get("llm_api_key") or ""
    result["llm_api_key"] = storage.mask_api_key(api_key) if api_key else ""
    result["plan_rules"] = merge_rules(config.get("plan_rules") or {})
    return result


def validate_plan_rules(raw: Any) -> Dict[str, float]:
    """校验 plan_rules 覆盖项，返回仅包含显式传入字段的字典"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="plan_rules 必须是对象")
    validated: Dict[str, float] = {}
    for key, value in raw.items():
        if key not in DEFAULT_RULES:
            raise HTTPException(status_code=400, detail=f"未知 plan_rules 字段: {key}")
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"plan_rules.{key} 必须是数字")
        if not math.isfinite(number):
            raise HTTPException(status_code=400, detail=f"plan_rules.{key} 必须是有限数字")
        validated[key] = number

    merged = merge_rules(validated)
    if merged["min_adx"] < 0:
        raise HTTPException(status_code=400, detail="min_adx 不能小于 0")
    if merged["min_sl_dist_pct"] <= 0 or merged["max_sl_dist_pct"] <= 0:
        raise HTTPException(status_code=400, detail="止损距离阈值必须大于 0")
    if merged["min_sl_dist_pct"] >= merged["max_sl_dist_pct"]:
        raise HTTPException(status_code=400, detail="min_sl_dist_pct 必须小于 max_sl_dist_pct")
    if merged["min_rr"] <= 0:
        raise HTTPException(status_code=400, detail="min_rr 必须大于 0")
    if not (0 < merged["max_loss_pct"] <= 100):
        raise HTTPException(status_code=400, detail="max_loss_pct 必须在 (0, 100] 范围内")
    if not (0 < merged["default_margin_pct"] <= 100):
        raise HTTPException(status_code=400, detail="default_margin_pct 必须在 (0, 100] 范围内")
    if not (0 < merged["min_margin_pct"] <= 100):
        raise HTTPException(status_code=400, detail="min_margin_pct 必须在 (0, 100] 范围内")
    if merged["stale_minutes"] <= 0:
        raise HTTPException(status_code=400, detail="stale_minutes 必须大于 0")
    return validated


# ============ 2FA 初始化与鉴权 ============

# 登录后回跳地址的白名单校验：只允许站内相对路径，且不含引号/换行/反斜杠，
# 防止开放重定向，也防止注入到登录页的 JS 字符串里逃逸。
_NEXT_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/?=&%+-]*$")


def _safe_next(raw: Optional[str], default: str = "/manage-panel") -> str:
    """校验 ?next= 参数，非法值一律回退到默认页面"""
    if not raw:
        return default
    if not raw.startswith("/") or raw.startswith("//"):
        return default
    if not _NEXT_PATH_RE.fullmatch(raw):
        return default
    return raw


@app.get("/manage-panel", response_class=HTMLResponse)
async def manage_panel(request: Request, next: Optional[str] = None):
    """后台管理面板；带 ?next= 时登录成功后回到原页面"""
    next_url = _safe_next(next)

    if not auth.is_totp_initialized():
        # 首次初始化页面
        secret = auth.generate_totp_secret()
        # 将 secret 存入 session 临时变量
        setup_secrets[request.client.host] = secret
        return get_setup_page(secret, next_url)

    # 检查登录状态
    session_id = request.cookies.get("session_id")
    if not auth.verify_session(session_id):
        return get_login_page(next_url)

    # 已登录且是从别的页面被带过来的，直接送回原页面
    if next_url != "/manage-panel":
        return RedirectResponse(next_url, status_code=303)

    return get_manage_page()


setup_secrets = {}  # 临时存储初始化密钥


@app.post("/api/auth/setup")
async def setup_2fa(request: Request, response: Response, data: auth.SetupRequest):
    """首次 2FA 初始化"""
    # 检查是否已初始化
    if auth.is_totp_initialized():
        raise HTTPException(status_code=403, detail="2FA 已初始化，接口已永久关闭")

    client_ip = request.client.host
    secret = setup_secrets.get(client_ip)

    if not secret:
        raise HTTPException(status_code=400, detail="未找到初始化密钥，请刷新页面重试")

    # 验证动态码
    if not auth.verify_totp_code(secret, data.code):
        raise HTTPException(status_code=400, detail="动态码校验失败")

    # 写入配置
    storage.set_config_value("totp_secret", secret)
    logger.info("2FA 初始化成功")

    # 创建会话
    session_id = auth.create_session()

    response.set_cookie(
        key="session_id",
        value=session_id,
        max_age=30 * 24 * 3600,  # 30 天
        httponly=True,
        samesite="lax",
        secure=True,
    )

    return {"success": True, "message": "初始化成功"}


@app.post("/api/auth/login")
async def login(request: Request, response: Response, data: auth.LoginRequest):
    """日常登录"""
    client_ip = request.client.host

    # 限流检查
    if not auth.check_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="尝试过于频繁，请稍后再试")

    totp_secret = storage.get_config_value("totp_secret")

    if not totp_secret:
        raise HTTPException(status_code=400, detail="2FA 未初始化")

    # 验证动态码
    if not auth.verify_totp_code(totp_secret, data.code):
        logger.warning(f"登录失败: {client_ip}")
        raise HTTPException(status_code=401, detail="动态码错误")

    # 创建会话
    session_id = auth.create_session()

    response.set_cookie(
        key="session_id",
        value=session_id,
        max_age=30 * 24 * 3600,
        httponly=True,
        samesite="lax",
        secure=True,
    )

    logger.info(f"登录成功: {client_ip}")
    return {"success": True, "message": "登录成功"}


@app.get("/api/auth/status")
async def auth_status(request: Request):
    """检查登录状态"""
    session_id = request.cookies.get("session_id")
    is_authenticated = auth.verify_session(session_id)
    is_initialized = auth.is_totp_initialized()

    return {
        "authenticated": is_authenticated,
        "totp_initialized": is_initialized
    }


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response):
    """登出"""
    session_id = request.cookies.get("session_id")
    auth.delete_session(session_id)
    response.delete_cookie("session_id")
    return {"success": True}


# ============ 后台管理接口 ============

@app.get("/api/admin/config")
async def get_admin_config(request: Request, session_id: Optional[str] = Cookie(None)):
    """获取配置"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    config = storage.load_config()
    return serialize_admin_config(config)


@app.post("/api/admin/config")
async def update_admin_config(
    request: Request,
    config_data: ConfigUpdateRequest,
    session_id: Optional[str] = Cookie(None)
):
    """更新配置"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    updates: Dict[str, Any] = {}

    # 更新字段（排除空值/脱敏 API Key）
    if config_data.llm_base_url is not None:
        updates["llm_base_url"] = config_data.llm_base_url
    if config_data.llm_api_key and "*" not in config_data.llm_api_key:
        updates["llm_api_key"] = config_data.llm_api_key
    if config_data.llm_model is not None:
        updates["llm_model"] = config_data.llm_model
    if config_data.enable_ai is not None:
        updates["enable_ai"] = config_data.enable_ai
    if config_data.symbols is not None:
        updates["symbols"] = config_data.symbols
    if config_data.atr_sl_multiplier is not None:
        updates["atr_sl_multiplier"] = config_data.atr_sl_multiplier
    if config_data.atr_tp_multiplier is not None:
        updates["atr_tp_multiplier"] = config_data.atr_tp_multiplier
    if config_data.max_funding_rate_pct is not None:
        updates["max_funding_rate_pct"] = config_data.max_funding_rate_pct
    if config_data.custom_rss_feeds is not None:
        updates["custom_rss_feeds"] = config_data.custom_rss_feeds
    if config_data.market_fallback_exchanges is not None:
        updates["market_fallback_exchanges"] = config_data.market_fallback_exchanges
    if config_data.plan_rules is not None:
        updates["plan_rules"] = validate_plan_rules(config_data.plan_rules)

    storage.update_config(updates)
    logger.info("配置已更新")

    return {"success": True}


@app.post("/api/admin/test-llm")
async def test_llm(
    request: Request,
    test_data: TestLLMRequest,
    session_id: Optional[str] = Cookie(None)
):
    """测试大模型连通性"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    import httpx

    stored = storage.load_config()
    api_key = (test_data.api_key or "").strip()
    if not api_key or "*" in api_key:
        api_key = stored.get("llm_api_key") or ""
    base_url = (test_data.base_url or "").strip() or (stored.get("llm_base_url") or "")
    model = (test_data.model or "").strip() or (stored.get("llm_model") or "")

    if not base_url.startswith(("http://", "https://")):
        return {"success": False, "error": "Base URL 必须以 http:// 或 https:// 开头"}
    if not api_key:
        return {"success": False, "error": "LLM API Key 未配置"}
    if not model:
        return {"success": False, "error": "模型名称未配置"}

    url = f"{base_url.rstrip('/')}/chat/completions"

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Hello, please respond with 'OK'."}],
        "max_tokens": 10
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }

    try:
        async with make_async_client(timeout=15) as client:
            response = await client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            result = response.json()
            return {
                "success": True,
                "message": "连接成功",
                "response": result["choices"][0]["message"]["content"]
            }
    except httpx.TimeoutException:
        return {"success": False, "error": "连接超时"}
    except httpx.HTTPStatusError as e:
        return {"success": False, "error": f"HTTP {e.response.status_code}: {e.response.text[:200]}"}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/api/admin/logs")
async def get_logs(request: Request, session_id: Optional[str] = Cookie(None)):
    """获取最近 50 行日志"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    if not LOG_FILE.exists():
        return {"logs": []}

    with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
        lines = list(deque(f, maxlen=50))

    return {"logs": lines}


class ResetTotpRequest(BaseModel):
    code: str


@app.post("/api/admin/reset-totp")
async def reset_totp(
    request: Request,
    reset_data: ResetTotpRequest,
    session_id: Optional[str] = Cookie(None)
):
    """验证当前动态码后重置 2FA 密钥"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    current_secret = storage.get_config_value("totp_secret")
    if not auth.verify_totp_code(current_secret, reset_data.code):
        raise HTTPException(status_code=400, detail="动态码错误")

    # 生成新密钥
    new_secret = auth.generate_totp_secret()
    storage.set_config_value("totp_secret", new_secret)

    logger.info("2FA 密钥已重置")

    return {
        "success": True,
        "new_secret": new_secret,
        "message": "密钥已重置，请重新绑定验证器"
    }


# ============ 看盘端接口 ============

@app.post("/api/signals/refresh", status_code=202)
async def refresh_signals(request: Request, session_id: Optional[str] = Cookie(None)):
    """异步触发流水线刷新"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    started, why = try_start("manual")
    if not started:
        raise HTTPException(status_code=409, detail=why)
    owner = pipeline_state.get("owner")

    def run_in_background():
        try:
            execute_pipeline(reason="manual", owner=owner)
        except Exception as e:
            logger.error(f"后台流水线失败: {e}")

    threading.Thread(target=run_in_background, daemon=True).start()

    return {"status": "started", "message": "流水线已启动"}


@app.get("/api/signals/status")
async def signal_status(request: Request, session_id: Optional[str] = Cookie(None)):
    """极轻量状态接口：供前端轮询比对版本号"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    version = read_latest_version()
    return {
        "is_running": pipeline_state["is_running"],
        "current_step": pipeline_state["current_step"],
        "version": version,
        "latest_version": version,
        "last_error": pipeline_state.get("last_error"),
    }


# ============ 2.0 新增 API：多周期数据查询 ============

SUPPORTED_PERIODS = ("1h", "4h", "1d", "7d", "30d")


@app.get("/api/signals/periods")
async def get_multi_period_signals(
    request: Request,
    symbol: str,
    period: str = "1h",
    session_id: Optional[str] = Cookie(None)
):
    """
    多周期 K 线查询
    period: 1h, 4h, 1d, 7d, 30d
    """
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    symbol = symbol.strip()
    if not symbol:
        raise HTTPException(status_code=400, detail="symbol 不能为空")
    if period not in SUPPORTED_PERIODS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的周期: {period}（支持: {', '.join(SUPPORTED_PERIODS)}）",
        )

    try:
        from database import DatabaseManager
        from pipeline.kline_aggregator import KlineAggregator
        from pipeline.runner import DB_PATH

        db = DatabaseManager(DB_PATH)
        aggregator = KlineAggregator(db)

        ohlcv = aggregator.get_multi_period_ohlcv(symbol, period, bars=120)
        source = "db"
        data_status = "ok"
        warning = ""

        if not ohlcv and period in ("1d", "7d", "30d"):
            ohlcv = aggregator.get_fallback_ohlcv_from_30m(symbol, period, bars=120)
            if ohlcv:
                source = "30m_derived"
                data_status = "partial"
                warning = "历史 1D 数据为空，已用最近 30 天 30m 数据临时聚合"
            else:
                source = "none"

        if not ohlcv:
            data_status = "no_data"
            warning = "暂无历史数据"
            trend = {}
        else:
            trend = aggregator.calculate_trend_indicators(ohlcv)
            if len(ohlcv) < 120:
                if data_status == "ok":
                    data_status = "partial"
                note = f"历史数据仅 {len(ohlcv)} 根（目标 120 根）"
                if len(ohlcv) < 20:
                    note += "，MA20 不可用"
                warning = f"{warning}；{note}" if warning else note

        return {
            "symbol": symbol,
            "period": period,
            "ohlcv": ohlcv,
            "indicators": trend,
            "data_status": data_status,
            "bars_count": len(ohlcv),
            "warning": warning,
            "source": source,
        }
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception(f"[多周期查询] 失败: {e}")
        raise HTTPException(status_code=500, detail="多周期查询失败")


class AIAnalysisRequest(BaseModel):
    symbol: str
    period: str = "4h"


@app.post("/api/signals/analyze")
async def trigger_ai_analysis(
    request: Request,
    analysis_req: AIAnalysisRequest,
    session_id: Optional[str] = Cookie(None)
):
    """
    按需触发 AI 深度分析（与主流水线对齐，无缓存）
    """
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    symbol = (analysis_req.symbol or "").strip().upper()
    period = analysis_req.period
    if not symbol:
        raise HTTPException(status_code=400, detail="symbol 不能为空")
    configured_symbols = storage.get_config_value("symbols", [])
    if symbol not in configured_symbols:
        raise HTTPException(status_code=400, detail=f"symbol 不在配置的 symbols 中: {symbol}")
    if period not in SUPPORTED_PERIODS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的周期: {period}（支持: {', '.join(SUPPORTED_PERIODS)}）",
        )

    try:
        from database import DatabaseManager
        from pipeline.ai_cache_manager import AICacheManager
        from pipeline.collectors import (
            collect_intelligence,
            fetch_fear_greed_index,
            fetch_realtime_tickers,
        )
        from pipeline.freshness import check_kline_freshness
        from pipeline.kline_aggregator import KlineAggregator
        from pipeline.realtime import build_realtime_block, latest_closed_30m_close
        from pipeline.runner import DB_PATH
        from pipeline.strategy_4h1h import Strategy4H1H

        db = DatabaseManager(DB_PATH)
        fresh, stale_reason = check_kline_freshness(db, symbol)
        if not fresh:
            return {
                "symbol": symbol,
                "period": period,
                "signal": {
                    "symbol": symbol,
                    "status": "stale_data",
                    "error": stale_reason or "K线数据过期，暂不给出策略",
                },
                "ai_analysis": None,
            }

        tickers = await fetch_realtime_tickers([symbol])
        realtime_info = tickers.get(symbol) or {}
        if not realtime_info.get("success"):
            return {
                "symbol": symbol,
                "period": period,
                "signal": {
                    "symbol": symbol,
                    "status": "no_realtime",
                    "error": "实时价拉取失败，暂不给出策略",
                },
                "ai_analysis": None,
            }

        aggregator = KlineAggregator(db)
        strategy = Strategy4H1H(aggregator)
        atr_sl = float(storage.get_config_value("atr_sl_multiplier", 1.5))
        atr_tp = float(storage.get_config_value("atr_tp_multiplier", 3.0))
        signal = strategy.generate_signal(symbol, atr_sl, atr_tp)
        if "error" in signal:
            return {
                "symbol": symbol,
                "period": period,
                "signal": signal,
                "ai_analysis": None,
            }
        signal["data_source"] = "db"
        signal["realtime"] = build_realtime_block(
            realtime_info, signal, latest_closed_30m_close(db, symbol)
        )

        intelligence = await collect_intelligence()
        fear_greed = await fetch_fear_greed_index()
        cache_manager = AICacheManager(db)
        analysis = await cache_manager.analyze_symbol(
            symbol, period, intelligence, fear_greed, signal
        )

        return {
            "symbol": symbol,
            "period": period,
            "signal": signal,
            "ai_analysis": analysis,
        }
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception(f"[AI 分析] 失败: {e}")
        raise HTTPException(status_code=500, detail="AI 分析失败")


@app.get("/api/morning-report")
async def get_morning_report(
    request: Request,
    date: Optional[str] = None,
    session_id: Optional[str] = Cookie(None)
):
    """
    获取每日早报（默认今日）
    """
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    try:
        from database import DatabaseManager
        from pipeline.runner import DB_PATH

        if date:
            try:
                datetime.strptime(date, "%Y-%m-%d")
            except ValueError:
                raise HTTPException(status_code=400, detail="date 格式必须为 YYYY-MM-DD")
        else:
            date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        db = DatabaseManager(DB_PATH)
        report = db.get_morning_report(date)

        if not report:
            raise HTTPException(status_code=404, detail=f"Report not found: {date}")

        return report
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[早报查询] 失败: {e}")
        raise HTTPException(status_code=500, detail="早报查询失败")


@app.get("/api/signals")
async def get_signals(request: Request, session_id: Optional[str] = Cookie(None)):
    """获取最新信号"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    if not LATEST_SIGNAL_FILE.exists():
        raise HTTPException(status_code=404, detail="暂无信号数据，请先触发刷新")

    with open(LATEST_SIGNAL_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    return data


class PlanRequest(BaseModel):
    balance: float
    leverage: float
    margin_pct: float = 0.0


@app.post("/api/plans/compute")
async def compute_trade_plan(
    req: PlanRequest, request: Request, session_id: Optional[str] = Cookie(None)
):
    """
    后端仓位试算：读最新信号 + 现拉实时价 → 计算「今天做不做、做哪一单、投多少」，
    每次结果都落库到 trade_plans（含输入、实时价、完整结果），返回 plan_id。
    """
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    if not (req.balance > 0 and req.leverage > 0) or req.leverage > 200 or req.margin_pct < 0:
        raise HTTPException(status_code=400, detail="余额/杠杆/单笔占比不合法")
    if not LATEST_SIGNAL_FILE.exists():
        raise HTTPException(status_code=404, detail="暂无信号数据，请先触发刷新")

    from database import DatabaseManager
    from pipeline.collectors import fetch_realtime_tickers
    from pipeline.position_planner import compute_plan, merge_rules
    from pipeline.runner import DB_PATH

    with open(LATEST_SIGNAL_FILE, "r", encoding="utf-8") as f:
        signal_doc = json.load(f)

    symbols = list((signal_doc.get("signals") or {}).keys())
    tickers = await fetch_realtime_tickers(symbols) if symbols else {}
    live_prices = {
        s: (t.get("price") if t.get("success") else None) for s, t in tickers.items()
    }

    age_min = None
    try:
        gen = datetime.fromisoformat(str(signal_doc.get("generated_at")).replace("Z", "+00:00"))
        age_min = (datetime.now(timezone.utc) - gen).total_seconds() / 60
    except Exception:
        pass

    plan = compute_plan(
        signal_doc,
        live_prices,
        req.balance,
        req.leverage,
        req.margin_pct,
        rules=merge_rules(storage.get_config_value("plan_rules", {})),
        signal_age_minutes=age_min,
    )
    plan["created_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    plan["live_prices"] = live_prices
    try:
        plan["plan_id"] = DatabaseManager(DB_PATH).insert_trade_plan(plan, live_prices)
    except Exception as e:
        logger.error(f"[仓位计划] 落库失败: {e}")
        plan["plan_id"] = None
        plan["warnings"].append("本次试算未能保存到数据库")
    return plan


# ---------- 实盘下单记录 ----------

class TradeCreate(BaseModel):
    plan_id: Optional[int] = None
    symbol: str
    direction: str  # long / short
    leverage: Optional[float] = None
    note: Optional[str] = None
    open: dict  # 开仓事件：price, qty, stop_loss, take_profit_1/2, fee, ts


def _planned_from_plan(db, plan_id: int, symbol: str) -> dict:
    """从某次仓位试算里取出该币种的计划值（best 或备选）"""
    row = db.get_trade_plan(plan_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"计划 #{plan_id} 不存在")
    result = json.loads(row["result_json"])
    for c in [result.get("best")] + (result.get("candidates") or []):
        if c and c.get("symbol") == symbol:
            keys = ("entry_type", "entry_price", "stop_loss", "take_profit_1",
                    "take_profit_2", "qty", "margin", "max_loss", "live_price")
            planned = {k: c.get(k) for k in keys}
            planned["direction"] = c.get("direction")
            return planned
    raise HTTPException(
        status_code=400,
        detail=f"计划 #{plan_id} 中不包含币种 {symbol}",
    )


def _ledger_db():
    from database import DatabaseManager
    from pipeline.runner import DB_PATH
    return DatabaseManager(DB_PATH)


def _now_z() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@app.post("/api/trades")
async def create_trade(req: TradeCreate, session_id: Optional[str] = Cookie(None)):
    """记录一笔实际开仓（可关联仓位计划 plan_id，偏差会自动计算）"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    from pipeline.trade_ledger import LedgerError, apply_events, deviation, validate_event

    symbol = (req.symbol or "").strip().upper()
    if not symbol:
        raise HTTPException(status_code=400, detail="symbol 不能为空")
    if req.leverage is not None and not (0 < req.leverage <= 200):
        raise HTTPException(status_code=400, detail="leverage 必须在 (0, 200] 范围内")
    if req.note is not None and len(req.note) > 500:
        raise HTTPException(status_code=400, detail="note 不能超过 500 字符")

    db = _ledger_db()
    planned = _planned_from_plan(db, req.plan_id, symbol) if req.plan_id else {}
    if req.plan_id:
        plan_direction = planned.get("direction")
        expected = "long" if plan_direction == "bullish" else "short" if plan_direction == "bearish" else None
        if expected and req.direction != expected:
            raise HTTPException(
                status_code=400,
                detail=f"交易方向 {req.direction} 与计划方向 {plan_direction} 不一致",
            )
    now = _now_z()
    try:
        ev = validate_event({**req.open, "type": "open", "ts": req.open.get("ts") or now}, None)
        state = apply_events(req.direction, [ev])
    except LedgerError as e:
        raise HTTPException(status_code=400, detail=str(e))
    dev = deviation(req.direction, planned, state)
    trade_id = db.create_trade(
        req.plan_id, symbol, req.direction, req.leverage, req.note, planned, ev, state, dev, now
    )
    return db.get_trade(trade_id)


@app.post("/api/trades/{trade_id}/events")
async def add_trade_event(trade_id: int, event: dict, session_id: Optional[str] = Cookie(None)):
    """追加一条事件：add / reduce / close / move_sl / move_tp / fee / note"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    from pipeline.trade_ledger import LedgerError, apply_events, deviation, validate_event

    db = _ledger_db()
    trade = db.get_trade(trade_id)
    if not trade:
        raise HTTPException(status_code=404, detail="交易不存在")
    now = _now_z()
    history = [{k: v for k, v in e.items() if k not in ("seq", "recorded_at")}
               for e in db.get_trade_events(trade_id)]
    try:
        prev = apply_events(trade["direction"], history)
        norm = validate_event({**event, "ts": event.get("ts") or now}, prev)
        state = apply_events(trade["direction"], history + [norm])
    except LedgerError as e:
        raise HTTPException(status_code=400, detail=str(e))
    dev = deviation(trade["direction"], trade["planned"], state)
    db.append_trade_event(trade_id, norm, state, dev, now)
    return db.get_trade(trade_id)


@app.get("/api/trades")
async def list_trades(status: Optional[str] = None, limit: int = 50,
                      session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    return {"trades": _ledger_db().list_trades(status, max(1, min(limit, 500)))}


@app.get("/api/trades/{trade_id}")
async def get_trade(trade_id: int, session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")
    db = _ledger_db()
    trade = db.get_trade(trade_id)
    if not trade:
        raise HTTPException(status_code=404, detail="交易不存在")
    trade["events"] = db.get_trade_events(trade_id)
    return trade


@app.get("/api/signals/schema")
async def get_schema(request: Request, session_id: Optional[str] = Cookie(None)):
    """返回前端对接文档"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    schema_path = Path(__file__).resolve().parents[2] / "SCHEMA.md"
    if not schema_path.exists():
        raise HTTPException(status_code=404, detail="SCHEMA.md 不存在")

    return PlainTextResponse(
        schema_path.read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8"
    )


@app.get("/health")
async def health():
    """健康检查"""
    return {"status": "healthy", "time": datetime.now(timezone.utc).isoformat()}


# ============ HTML 页面 ============

def get_setup_page(secret: str, next_url: str = "/manage-panel") -> str:
    """首次初始化页面；初始化成功后跳回 next_url"""
    return f"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>首次安全初始化</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            min-height: 100vh;
            display: flex;
            align-items: center;
            justify-content: center;
            padding: 20px;
        }}
        .container {{
            background: white;
            border-radius: 16px;
            padding: 40px;
            max-width: 600px;
            width: 100%;
            box-shadow: 0 20px 60px rgba(0,0,0,0.3);
        }}
        h1 {{ color: #333; margin-bottom: 10px; font-size: 28px; }}
        .subtitle {{ color: #666; margin-bottom: 30px; font-size: 14px; }}
        .secret-box {{
            background: #f5f5f5;
            border: 2px solid #ddd;
            border-radius: 8px;
            padding: 20px;
            margin: 20px 0;
            text-align: center;
        }}
        .secret-code {{
            font-family: 'Courier New', monospace;
            font-size: 24px;
            font-weight: bold;
            letter-spacing: 2px;
            color: #333;
            word-break: break-all;
            margin: 10px 0;
        }}
        .copy-btn {{
            background: #667eea;
            color: white;
            border: none;
            padding: 10px 20px;
            border-radius: 6px;
            cursor: pointer;
            margin-top: 10px;
        }}
        .copy-btn:hover {{ background: #5568d3; }}
        input[type="text"] {{
            width: 100%;
            padding: 15px;
            font-size: 18px;
            text-align: center;
            letter-spacing: 8px;
            border: 2px solid #ddd;
            border-radius: 8px;
            margin: 20px 0;
            font-family: 'Courier New', monospace;
        }}
        .submit-btn {{
            width: 100%;
            padding: 15px;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            color: white;
            border: none;
            border-radius: 8px;
            font-size: 16px;
            font-weight: bold;
            cursor: pointer;
        }}
        .submit-btn:hover {{ opacity: 0.9; }}
        .steps {{ margin: 20px 0; line-height: 1.8; }}
        .steps li {{ margin: 10px 0; color: #555; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>🔐 首次安全初始化</h1>
        <p class="subtitle">请按照以下步骤完成 2FA 绑定</p>

        <ol class="steps">
            <li>下载验证器 App（如 Google Authenticator、1Password 等）</li>
            <li>选择"手动输入密钥"</li>
            <li>输入下方密钥：</li>
        </ol>

        <div class="secret-box">
            <div style="color:#888;font-size:12px;margin-bottom:10px;">Base32 密钥</div>
            <div class="secret-code" id="secret">{secret}</div>
            <button class="copy-btn" onclick="copySecret()">📋 复制密钥</button>
        </div>

        <ol class="steps" start="4">
            <li>输入 App 生成的 6 位动态码</li>
        </ol>

        <input type="text" id="code" placeholder="000000" maxlength="6">

        <button class="submit-btn" onclick="submitSetup()">完成初始化</button>
    </div>

    <script>
        function copySecret() {{
            const secret = document.getElementById('secret').textContent;
            navigator.clipboard.writeText(secret).then(() => {{
                alert('密钥已复制到剪贴板');
            }});
        }}

        async function submitSetup() {{
            const code = document.getElementById('code').value.trim();
            if (code.length !== 6) {{
                alert('请输入 6 位动态码');
                return;
            }}

            try {{
                const res = await fetch('/api/auth/setup', {{
                    method: 'POST',
                    headers: {{ 'Content-Type': 'application/json' }},
                    body: JSON.stringify({{ code }})
                }});

                const data = await res.json();

                if (res.ok) {{
                    alert('初始化成功！即将跳转...');
                    window.location.href = '{next_url}';
                }} else {{
                    alert('初始化失败: ' + data.detail);
                }}
            }} catch (e) {{
                alert('请求失败: ' + e.message);
            }}
        }}
    </script>
</body>
</html>
"""


def get_login_page(next_url: str = "/manage-panel") -> str:
    """登录页面；登录成功后跳回 next_url"""
    html = """
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>登录</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            min-height: 100vh;
            display: flex;
            align-items: center;
            justify-content: center;
            padding: 20px;
        }
        .container {
            background: white;
            border-radius: 16px;
            padding: 40px;
            max-width: 400px;
            width: 100%;
            box-shadow: 0 20px 60px rgba(0,0,0,0.3);
        }
        h1 { color: #333; margin-bottom: 30px; text-align: center; }
        input[type="text"] {
            width: 100%;
            padding: 15px;
            font-size: 24px;
            text-align: center;
            letter-spacing: 8px;
            border: 2px solid #ddd;
            border-radius: 8px;
            margin: 20px 0;
            font-family: 'Courier New', monospace;
        }
        .submit-btn {
            width: 100%;
            padding: 15px;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            color: white;
            border: none;
            border-radius: 8px;
            font-size: 16px;
            font-weight: bold;
            cursor: pointer;
        }
        .submit-btn:hover { opacity: 0.9; }
    </style>
</head>
<body>
    <div class="container">
        <h1>🔐 登录验证</h1>
        <input type="text" id="code" placeholder="000000" maxlength="6" autofocus>
        <button class="submit-btn" onclick="submitLogin()">验证登录</button>
    </div>
    <script>
        async function submitLogin() {
            const code = document.getElementById('code').value.trim();
            if (code.length !== 6) {
                alert('请输入 6 位动态码');
                return;
            }

            try {
                const res = await fetch('/api/auth/login', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ code })
                });

                const data = await res.json();

                if (res.ok) {
                    window.location.href = '__NEXT_URL__';
                } else {
                    alert('登录失败: ' + data.detail);
                }
            } catch (e) {
                alert('请求失败: ' + e.message);
            }
        }

        document.getElementById('code').addEventListener('keydown', (e) => {
            if (e.key === 'Enter') submitLogin();
        });
    </script>
</body>
</html>
"""
    return html.replace("__NEXT_URL__", next_url)


def get_manage_page() -> str:
    """管理面板页面（简化版，详见完整代码）"""
    return """
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>后台管理</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
            background: #f5f5f5;
            padding: 20px;
        }
        .container { max-width: 1200px; margin: 0 auto; }
        h1 { color: #333; margin-bottom: 30px; }
        .card {
            background: white;
            border-radius: 12px;
            padding: 24px;
            margin-bottom: 20px;
            box-shadow: 0 2px 8px rgba(0,0,0,0.1);
        }
        .card h2 { color: #667eea; font-size: 18px; margin-bottom: 16px; }
        label { display: block; color: #666; font-size: 14px; margin: 12px 0 6px; }
        input, select, textarea {
            width: 100%;
            padding: 10px;
            border: 1px solid #ddd;
            border-radius: 6px;
            font-size: 14px;
        }
        button {
            background: #667eea;
            color: white;
            border: none;
            padding: 10px 20px;
            border-radius: 6px;
            cursor: pointer;
            margin-top: 12px;
        }
        button:hover { background: #5568d3; }
        .btn-danger { background: #dc3545; }
        .btn-danger:hover { background: #c82333; }
        .btn-success { background: #28a745; }
        .btn-success:hover { background: #218838; }
        pre {
            background: #f8f9fa;
            padding: 16px;
            border-radius: 6px;
            overflow-x: auto;
            font-size: 12px;
            max-height: 400px;
        }
        .row { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
        @media (max-width: 768px) { .row { grid-template-columns: 1fr; } }
        .status { padding: 8px 12px; border-radius: 4px; font-size: 14px; }
        .status.success { background: #d4edda; color: #155724; }
        .status.error { background: #f8d7da; color: #721c24; }
    </style>
</head>
<body>
    <div class="container">
        <h1>🛠️ 后台管理控制台</h1>

        <div class="card">
            <h2>🤖 大模型配置</h2>
            <label>Base URL</label>
            <input id="llm_base_url" placeholder="https://api.deepseek.com/v1">
            <label>API Key</label>
            <input id="llm_api_key" type="password" placeholder="sk-...">
            <label>模型名称</label>
            <input id="llm_model" placeholder="deepseek-chat">
            <label>
                <input type="checkbox" id="enable_ai" style="width:auto;"> 启用 AI 分析
            </label>
            <button onclick="testLLM()" class="btn-success">测试连通性</button>
            <button onclick="saveConfig()">保存配置</button>
            <div id="llm_status"></div>
        </div>

        <div class="card">
            <h2>📊 量化指标配置</h2>
            <label>监控币种（逗号分隔）</label>
            <input id="symbols" placeholder="BTC/USDT, ETH/USDT, SOL/USDT">
            <div class="row">
                <div>
                    <label>ATR 止损倍数</label>
                    <input id="atr_sl_multiplier" type="number" step="0.1">
                </div>
                <div>
                    <label>ATR 止盈倍数</label>
                    <input id="atr_tp_multiplier" type="number" step="0.1">
                </div>
            </div>
            <label>最大资金费率阈值 (%)</label>
            <input id="max_funding_rate_pct" type="number" step="0.01">
            <label>备用行情源（逗号分隔，留空则只用 Binance；如 okx）</label>
            <input id="market_fallback_exchanges" placeholder="留空">
            <button onclick="saveConfig()">保存配置</button>
        </div>

        <div class="card">
            <h2>🎯 仓位规则配置</h2>
            <div class="row">
                <div>
                    <label>最小 ADX</label>
                    <input id="pr_min_adx" type="number" step="0.1">
                </div>
                <div>
                    <label>最小盈亏比</label>
                    <input id="pr_min_rr" type="number" step="0.1">
                </div>
            </div>
            <div class="row">
                <div>
                    <label>最小止损距离 (%)</label>
                    <input id="pr_min_sl_dist_pct" type="number" step="0.1">
                </div>
                <div>
                    <label>最大止损距离 (%)</label>
                    <input id="pr_max_sl_dist_pct" type="number" step="0.1">
                </div>
            </div>
            <div class="row">
                <div>
                    <label>单笔最大亏损占余额 (%)</label>
                    <input id="pr_max_loss_pct" type="number" step="0.1">
                </div>
                <div>
                    <label>默认单笔占比 (%)</label>
                    <input id="pr_default_margin_pct" type="number" step="0.1">
                </div>
            </div>
            <div class="row">
                <div>
                    <label>最小单笔占比 (%)</label>
                    <input id="pr_min_margin_pct" type="number" step="0.1">
                </div>
                <div>
                    <label>信号过期时间 (分钟)</label>
                    <input id="pr_stale_minutes" type="number" step="1">
                </div>
            </div>
            <button onclick="saveConfig()">保存配置</button>
        </div>

        <div class="card">
            <h2>🎯 1H 短线仓位规则配置</h2>
            <div class="row">
                <div><label>最小 ADX</label><input id="pr1_min_adx" type="number" step="0.1"></div>
                <div><label>最小盈亏比</label><input id="pr1_min_rr" type="number" step="0.1"></div>
            </div>
            <div class="row">
                <div><label>最小止损距离 (%)</label><input id="pr1_min_sl_dist_pct" type="number" step="0.1"></div>
                <div><label>最大止损距离 (%)</label><input id="pr1_max_sl_dist_pct" type="number" step="0.1"></div>
            </div>
            <div class="row">
                <div><label>单笔最大亏损占余额 (%)</label><input id="pr1_max_loss_pct" type="number" step="0.1"></div>
                <div><label>默认单笔占比 (%)</label><input id="pr1_default_margin_pct" type="number" step="0.1"></div>
            </div>
            <div class="row">
                <div><label>最小单笔占比 (%)</label><input id="pr1_min_margin_pct" type="number" step="0.1"></div>
                <div><label>信号过期时间 (分钟)</label><input id="pr1_stale_minutes" type="number" step="1"></div>
            </div>
            <label><input type="checkbox" id="enable_derivatives" style="width:auto;"> 启用衍生品数据（测试版）</label>
            <label><input type="checkbox" id="derivatives_veto_enabled" style="width:auto;"> 开启衍生品拥挤否决</label>
            <label>引擎模式（重启生效）</label>
            <select id="engine_mode"><option value="auto">auto</option><option value="v4">v4</option><option value="legacy">legacy</option></select>
            <button onclick="saveConfig()">保存配置</button>
        </div>

        <div class="card">
            <h2>📰 自定义 RSS 源</h2>
            <label>RSS URL（每行一个）</label>
            <textarea id="custom_rss_feeds" rows="4" placeholder="https://example.com/rss"></textarea>
            <button onclick="saveConfig()">保存配置</button>
        </div>

        <div class="card">
            <h2>🔐 安全设置</h2>
            <label>验证当前动态码以重置 2FA</label>
            <input id="reset_code" maxlength="6" placeholder="000000">
            <button onclick="resetTotp()" class="btn-danger">重置 2FA 密钥</button>
            <div id="reset_status"></div>
        </div>

        <div class="card">
            <h2>📝 运行日志（最近 50 行）</h2>
            <button onclick="loadLogs()">刷新日志</button>
            <pre id="logs">点击"刷新日志"加载</pre>
        </div>

        <div class="card">
            <h2>🔄 操作</h2>
            <button onclick="triggerRefresh()">手动触发刷新</button>
            <button onclick="logout()" class="btn-danger">登出</button>
            <div id="refresh_status"></div>
        </div>
    </div>

    <script>
        async function loadConfig() {
            try {
                const res = await fetch('/api/admin/config');
                if (res.status === 401) {
                    window.location.reload();
                    return;
                }
                const config = await res.json();

                document.getElementById('llm_base_url').value = config.llm_base_url || '';
                const keyInput = document.getElementById('llm_api_key');
                keyInput.value = '';
                keyInput.placeholder = config.llm_api_key ? '已配置（留空保持不变）' : 'sk-...';
                document.getElementById('llm_model').value = config.llm_model || '';
                document.getElementById('enable_ai').checked = config.enable_ai !== false;
                document.getElementById('symbols').value = (config.symbols || []).join(', ');
                document.getElementById('atr_sl_multiplier').value = config.atr_sl_multiplier || 1.5;
                document.getElementById('atr_tp_multiplier').value = config.atr_tp_multiplier || 3.0;
                document.getElementById('max_funding_rate_pct').value = config.max_funding_rate_pct || 0.05;
                document.getElementById('market_fallback_exchanges').value = (config.market_fallback_exchanges || []).join(', ');

                const rules = config.plan_rules || {};
                document.getElementById('pr_min_adx').value = rules.min_adx ?? 25;
                document.getElementById('pr_min_rr').value = rules.min_rr ?? 1.5;
                document.getElementById('pr_min_sl_dist_pct').value = rules.min_sl_dist_pct ?? 2;
                document.getElementById('pr_max_sl_dist_pct').value = rules.max_sl_dist_pct ?? 4;
                document.getElementById('pr_max_loss_pct').value = rules.max_loss_pct ?? 5;
                document.getElementById('pr_default_margin_pct').value = rules.default_margin_pct ?? 3;
                document.getElementById('pr_min_margin_pct').value = rules.min_margin_pct ?? 1;
                document.getElementById('pr_stale_minutes').value = rules.stale_minutes ?? 150;

                const rules1h = config.plan_rules_1h || {};
                document.getElementById('pr1_min_adx').value = rules1h.min_adx ?? 20;
                document.getElementById('pr1_min_rr').value = rules1h.min_rr ?? 1.5;
                document.getElementById('pr1_min_sl_dist_pct').value = rules1h.min_sl_dist_pct ?? 1;
                document.getElementById('pr1_max_sl_dist_pct').value = rules1h.max_sl_dist_pct ?? 2.5;
                document.getElementById('pr1_max_loss_pct').value = rules1h.max_loss_pct ?? 5;
                document.getElementById('pr1_default_margin_pct').value = rules1h.default_margin_pct ?? 3;
                document.getElementById('pr1_min_margin_pct').value = rules1h.min_margin_pct ?? 1;
                document.getElementById('pr1_stale_minutes').value = rules1h.stale_minutes ?? 90;
                if (document.getElementById('enable_derivatives')) {
                    document.getElementById('enable_derivatives').checked = config.enable_derivatives !== false;
                    document.getElementById('derivatives_veto_enabled').checked = !!config.derivatives_veto_enabled;
                    document.getElementById('engine_mode').value = config.engine_mode || 'auto';
                }

                // 自定义 RSS
                const feeds = config.custom_rss_feeds || [];
                document.getElementById('custom_rss_feeds').value = feeds.map(f => f.url).join('\\n');

            } catch (e) {
                console.error(e);
            }
        }

        async function saveConfig() {
            const symbols = document.getElementById('symbols').value.split(',').map(s => s.trim()).filter(s => s);
            const rssUrls = document.getElementById('custom_rss_feeds').value.split('\\n').map(s => s.trim()).filter(s => s);
            const customFeeds = rssUrls.map(url => ({ url, tag: '[CUSTOM]' }));

            const ruleIds = {
                min_adx: 'pr_min_adx',
                min_rr: 'pr_min_rr',
                min_sl_dist_pct: 'pr_min_sl_dist_pct',
                max_sl_dist_pct: 'pr_max_sl_dist_pct',
                max_loss_pct: 'pr_max_loss_pct',
                default_margin_pct: 'pr_default_margin_pct',
                min_margin_pct: 'pr_min_margin_pct',
                stale_minutes: 'pr_stale_minutes'
            };
            const planRules = {};
            Object.keys(ruleIds).forEach(function(key) {
                const v = parseFloat(document.getElementById(ruleIds[key]).value);
                if (isFinite(v)) planRules[key] = v;
            });

            const planRules1h = {};
            const ruleIds1h = {
                min_adx: 'pr1_min_adx', min_rr: 'pr1_min_rr',
                min_sl_dist_pct: 'pr1_min_sl_dist_pct', max_sl_dist_pct: 'pr1_max_sl_dist_pct',
                max_loss_pct: 'pr1_max_loss_pct', default_margin_pct: 'pr1_default_margin_pct',
                min_margin_pct: 'pr1_min_margin_pct', stale_minutes: 'pr1_stale_minutes'
            };
            Object.keys(ruleIds1h).forEach(function(key) {
                const el = document.getElementById(ruleIds1h[key]);
                const v = el ? parseFloat(el.value) : NaN;
                if (isFinite(v)) planRules1h[key] = v;
            });

            const payload = {
                llm_base_url: document.getElementById('llm_base_url').value,
                llm_model: document.getElementById('llm_model').value,
                enable_ai: document.getElementById('enable_ai').checked,
                symbols: symbols,
                atr_sl_multiplier: parseFloat(document.getElementById('atr_sl_multiplier').value),
                atr_tp_multiplier: parseFloat(document.getElementById('atr_tp_multiplier').value),
                max_funding_rate_pct: parseFloat(document.getElementById('max_funding_rate_pct').value),
                custom_rss_feeds: customFeeds,
                plan_rules: planRules,
                plan_rules_1h: planRules1h,
                market_fallback_exchanges: document.getElementById('market_fallback_exchanges').value
                    .split(',').map(s => s.trim()).filter(s => s)
            };
            if (document.getElementById('enable_derivatives')) {
                payload.enable_derivatives = document.getElementById('enable_derivatives').checked;
                payload.derivatives_veto_enabled = document.getElementById('derivatives_veto_enabled').checked;
                payload.engine_mode = document.getElementById('engine_mode').value;
            }
            const keyVal = document.getElementById('llm_api_key').value.trim();
            if (keyVal) payload.llm_api_key = keyVal;

            try {
                const res = await fetch('/api/admin/config', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });

                if (res.ok) {
                    alert('配置已保存');
                    loadConfig();
                } else {
                    const data = await res.json().catch(function() { return {}; });
                    alert('保存失败: ' + (data.detail || ('HTTP ' + res.status)));
                }
            } catch (e) {
                alert('请求失败: ' + e.message);
            }
        }

        async function testLLM() {
            const statusDiv = document.getElementById('llm_status');
            statusDiv.innerHTML = '<div class="status">测试中...</div>';

            const payload = {
                base_url: document.getElementById('llm_base_url').value,
                api_key: document.getElementById('llm_api_key').value,
                model: document.getElementById('llm_model').value
            };

            try {
                const res = await fetch('/api/admin/test-llm', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });

                const data = await res.json();

                if (data.success) {
                    statusDiv.innerHTML = '<div class="status success">✓ 连接成功</div>';
                } else {
                    statusDiv.innerHTML = '<div class="status error">✗ ' + (data.error || '连接失败') + '</div>';
                }
            } catch (e) {
                statusDiv.innerHTML = '<div class="status error">✗ ' + e.message + '</div>';
            }
        }

        async function resetTotp() {
            const code = document.getElementById('reset_code').value.trim();
            const statusDiv = document.getElementById('reset_status');

            if (code.length !== 6) {
                alert('请输入 6 位动态码');
                return;
            }

            if (!confirm('确定要重置 2FA 密钥吗？旧密钥将失效')) {
                return;
            }

            try {
                const res = await fetch('/api/admin/reset-totp', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ code })
                });

                const data = await res.json();

                if (res.ok) {
                    statusDiv.innerHTML = '<div class="status success">新密钥: <code>' + data.new_secret + '</code><br>请立即绑定到验证器</div>';
                } else {
                    statusDiv.innerHTML = '<div class="status error">✗ ' + data.detail + '</div>';
                }
            } catch (e) {
                statusDiv.innerHTML = '<div class="status error">✗ ' + e.message + '</div>';
            }
        }

        async function loadLogs() {
            try {
                const res = await fetch('/api/admin/logs');
                const data = await res.json();
                document.getElementById('logs').textContent = (data.logs || []).join('');
            } catch (e) {
                document.getElementById('logs').textContent = '加载失败: ' + e.message;
            }
        }

        async function triggerRefresh() {
            const statusDiv = document.getElementById('refresh_status');
            statusDiv.innerHTML = '<div class="status">启动中...</div>';

            try {
                const res = await fetch('/api/signals/refresh', { method: 'POST' });

                if (res.status === 202) {
                    statusDiv.innerHTML = '<div class="status success">流水线已启动，请稍后查看</div>';
                } else if (res.status === 409) {
                    statusDiv.innerHTML = '<div class="status error">流水线正在运行中</div>';
                } else {
                    statusDiv.innerHTML = '<div class="status error">启动失败</div>';
                }
            } catch (e) {
                statusDiv.innerHTML = '<div class="status error">✗ ' + e.message + '</div>';
            }
        }

        async function logout() {
            await fetch('/api/auth/logout', { method: 'POST' });
            window.location.href = '/manage-panel';
        }

        // 页面加载时初始化
        loadConfig();
    </script>
</body>
</html>
"""
