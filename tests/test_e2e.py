"""
全链路端到端测试：
纯字符串 2FA 初始化 → 登录 → 修改配置 → 异步刷新与版本号变更 → 读取 /api/signals
"""
import json
import re
import time
from datetime import datetime, timedelta, timezone

import pyotp

import auth
import server
import storage
from database import DatabaseManager
from pipeline import ai_cache_manager, runner


def _seed_30m_bars(db, symbol: str, base_price: float, step: float):
    """写入约 30 天已收盘 30m K 线，保证可聚合出 >=144 根 4H K 线。"""
    end = datetime.now(timezone.utc).replace(
        minute=(datetime.now(timezone.utc).minute // 30) * 30,
        second=0,
        microsecond=0,
    )
    n = 30 * 48
    start = end - timedelta(minutes=30 * n)
    rows = []
    for i in range(n):
        ts = int((start + timedelta(minutes=30 * i)).timestamp() * 1000)
        price = base_price * (1 + step) ** i
        rows.append([
            ts,
            price * 0.999,
            price * 1.002,
            price * 0.998,
            price,
            1000.0 if i < n - 1 else 2000.0,
        ])
    db.upsert_klines_30m(symbol, rows)


def _patch_pipeline(monkeypatch, symbols=None):
    symbols = symbols or ["BTC/USDT", "ETH/USDT"]
    storage.set_config_value("symbols", symbols)
    db = DatabaseManager(runner.DB_PATH)
    for symbol, base, step in (
        ("BTC/USDT", 20000.0, 0.0004),
        ("ETH/USDT", 2000.0, 0.0003),
    ):
        if symbol in symbols:
            _seed_30m_bars(db, symbol, base, step)

    class FakeCollector:
        def __init__(self, _db):
            pass

        async def collect_all_symbols(self):
            return {
                "collected_at": datetime.now(timezone.utc).isoformat(),
                "results": {
                    s: {
                        "symbol": s,
                        "success": True,
                        "mode": "incremental",
                        "bars_updated": 0,
                        "exchange": "fake",
                    }
                    for s in symbols
                },
                "success_count": len(symbols),
                "failure_count": 0,
            }

    async def fake_realtime_tickers(syms):
        out = {}
        for s in syms:
            row = db.conn.execute(
                "SELECT close FROM klines_30m WHERE symbol = ? ORDER BY open_time DESC LIMIT 1",
                (s,),
            ).fetchone()
            out[s] = {
                "success": True,
                "price": float(row["close"]) if row else 100.0,
                "ts": datetime.now(timezone.utc).isoformat(),
                "exchange": "fake",
            }
        return out

    async def fake_intelligence():
        return {
            "fed_macro": [{"title": "FOMC holds rates", "tag": "[美联储]", "link": "https://example.com/1", "published": ""}],
            "wall_street": [{"title": "ETF inflows", "tag": "[ETF]", "link": "https://example.com/2", "published": ""}],
            "crypto_giants": [{"title": "SEC approves", "tag": "[监管]", "link": "https://example.com/3", "published": ""}],
            "custom": [],
        }

    async def fake_fear_greed():
        return {
            "today": {"value": 55, "classification": "Greed", "timestamp": "0"},
            "yesterday": {"value": 50, "classification": "Neutral"},
        }

    async def fake_briefing(intelligence, fear_greed, signals):
        return {
            "enabled": True,
            "macro_and_fed": "美联储维持利率不变",
            "wall_street_flow": "ETF 资金净流入",
            "crypto_giants": "MicroStrategy 继续增持",
            "market_sentiment_label": "贪婪",
            "coins": {s: f"{s} 分析" for s in signals},
        }

    monkeypatch.setattr(runner, "KlineCollector", FakeCollector)
    monkeypatch.setattr(runner, "fetch_realtime_tickers", fake_realtime_tickers)
    monkeypatch.setattr(runner, "collect_intelligence", fake_intelligence)
    monkeypatch.setattr(runner, "fetch_fear_greed_index", fake_fear_greed)
    monkeypatch.setattr(ai_cache_manager, "generate_briefing", fake_briefing)
    return db


# ---------------- 2FA 初始化 ----------------

def test_setup_page_shows_base32_secret(client):
    resp = client.get("/manage-panel")
    assert resp.status_code == 200
    assert "首次安全初始化" in resp.text
    match = re.search(r'id="secret">([A-Z2-7]{16,})<', resp.text)
    assert match, "页面需以大号等宽字体展示 Base32 密钥"
    assert "复制密钥" in resp.text


def test_setup_with_wrong_code_fails(client):
    client.get("/manage-panel")
    resp = client.post("/api/auth/setup", json={"code": "000000"})
    assert resp.status_code == 400
    assert storage.get_config_value("totp_secret") == ""


def test_setup_success_and_endpoint_closed(initialized_client):
    client, secret = initialized_client

    # 再次调用必须 403
    code = pyotp.TOTP(secret).now()
    resp = client.post("/api/auth/setup", json={"code": code})
    assert resp.status_code == 403

    # 已下发会话 Cookie，状态应为已登录
    status = client.get("/api/auth/status").json()
    assert status["authenticated"] is True
    assert status["totp_initialized"] is True


# ---------------- 登录与限流 ----------------

def test_login_flow(client, initialized_client):
    _, secret = initialized_client
    client.post("/api/auth/logout")

    status = client.get("/api/auth/status").json()
    assert status["authenticated"] is False

    resp = client.post("/api/auth/login", json={"code": pyotp.TOTP(secret).now()})
    assert resp.status_code == 200

    assert client.get("/api/auth/status").json()["authenticated"] is True


def test_login_rate_limit(client, initialized_client):
    _, secret = initialized_client
    client.post("/api/auth/logout")
    auth.login_attempts.clear()

    codes = [pyotp.TOTP(secret).now()] * 6
    results = [client.post("/api/auth/login", json={"code": c}).status_code for c in codes]

    assert results[:5] == [200] * 5
    assert results[5] == 429


def test_login_wrong_code(client, initialized_client):
    client.post("/api/auth/logout")
    auth.login_attempts.clear()
    resp = client.post("/api/auth/login", json={"code": "123456"})
    assert resp.status_code == 401


# ---------------- 鉴权保护 ----------------

def test_protected_endpoints_require_auth(client):
    assert client.get("/api/signals").status_code == 401
    assert client.get("/api/signals/status").status_code == 401
    assert client.post("/api/signals/refresh").status_code == 401
    assert client.get("/api/admin/config").status_code == 401
    assert client.get("/api/admin/logs").status_code == 401


# ---------------- 配置管理 ----------------

def test_config_api_key_masked(initialized_client):
    client, _ = initialized_client
    storage.set_config_value("llm_api_key", "sk-1234567890abcdef")

    resp = client.get("/api/admin/config")
    assert resp.status_code == 200
    masked = resp.json()["llm_api_key"]
    assert masked != "sk-1234567890abcdef"
    assert masked.startswith("sk-1") and masked.endswith("cdef")


def test_update_config(initialized_client):
    client, _ = initialized_client

    payload = {
        "symbols": ["BTC/USDT", "DOGE/USDT"],
        "atr_sl_multiplier": 2.0,
        "atr_tp_multiplier": 4.0,
        "max_funding_rate_pct": 0.08,
        "custom_rss_feeds": [{"url": "https://example.com/rss", "tag": "[CUSTOM]"}],
        "llm_model": "deepseek-v4.1-flash",
        "enable_ai": False,
    }
    resp = client.post("/api/admin/config", json=payload)
    assert resp.status_code == 200

    cfg = storage.load_config()
    assert cfg["symbols"] == ["BTC/USDT", "DOGE/USDT"]
    assert cfg["atr_sl_multiplier"] == 2.0
    assert cfg["atr_tp_multiplier"] == 4.0
    assert cfg["max_funding_rate_pct"] == 0.08
    assert cfg["custom_rss_feeds"] == [{"url": "https://example.com/rss", "tag": "[CUSTOM]"}]
    assert cfg["llm_model"] == "deepseek-v4.1-flash"
    assert cfg["enable_ai"] is False


def test_masked_api_key_not_overwritten(initialized_client):
    """前端回传脱敏串时不得覆盖真实 Key"""
    client, _ = initialized_client
    storage.set_config_value("llm_api_key", "sk-1234567890abcdef")

    masked = client.get("/api/admin/config").json()["llm_api_key"]
    client.post("/api/admin/config", json={"llm_api_key": masked})

    assert storage.get_config_value("llm_api_key") == "sk-1234567890abcdef"


def test_config_file_permissions(monkeypatch):
    calls = []

    def fake_chmod(path, mode):
        calls.append((str(path), mode))

    monkeypatch.setattr(storage.os, "chmod", fake_chmod)
    storage.save_config(storage.load_config())
    assert any(path.endswith("system_config.json") and mode == 0o600 for path, mode in calls)


# ---------------- 异步刷新与版本号 ----------------

def test_async_refresh_and_version_bump(initialized_client, monkeypatch):
    client, _ = initialized_client
    _patch_pipeline(monkeypatch)

    assert client.get("/api/signals/status").json().get("version", 0) == 0

    resp = client.post("/api/signals/refresh")
    assert resp.status_code == 202

    # 等待后台线程完成
    deadline = time.time() + 30
    while time.time() < deadline:
        status = client.get("/api/signals/status").json()
        if not status["is_running"] and status.get("version", 0) >= 1:
            break
        time.sleep(0.1)

    status = client.get("/api/signals/status").json()
    assert status["is_running"] is False
    assert status.get("version", 0) == 1

    data = client.get("/api/signals").json()
    assert data["version"] == 1
    assert "generated_at" in data
    assert "BTC/USDT" in data["signals"]
    assert data["signals"]["BTC/USDT"]["direction_4h"]["direction"] in (
        "bullish", "bearish", "neutral",
    )
    assert data["signals"]["BTC/USDT"]["timing_1h"]["close"] > 0
    assert "ai_analyses" in data and "BTC/USDT" in data["ai_analyses"]
    assert "realtime" in data["signals"]["BTC/USDT"]

    # 第二次刷新 → 版本递增
    resp = client.post("/api/signals/refresh")
    assert resp.status_code == 202

    deadline = time.time() + 30
    while time.time() < deadline:
        status = client.get("/api/signals/status").json()
        if not status["is_running"] and status.get("version", 0) >= 2:
            break
        time.sleep(0.1)

    assert client.get("/api/signals").json()["version"] == 2

    # 历史留痕
    history_lines = (storage.DATA_DIR / "history_signals.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(history_lines) == 2
    assert json.loads(history_lines[-1])["version"] == 2


def test_refresh_conflict_when_running(initialized_client, monkeypatch):
    client, _ = initialized_client
    server.pipeline_state["is_running"] = True

    resp = client.post("/api/signals/refresh")
    assert resp.status_code == 409

    server.pipeline_state["is_running"] = False


def test_scheduled_skipped_within_30min(initialized_client, monkeypatch):
    """距上次手动刷新不足 30 分钟时，定时任务应跳过"""
    client, _ = initialized_client
    _patch_pipeline(monkeypatch)

    # 先手动刷新一次，写入 last_manual_refresh
    client.post("/api/signals/refresh")
    deadline = time.time() + 30
    while time.time() < deadline:
        if not client.get("/api/signals/status").json()["is_running"]:
            break
        time.sleep(0.1)

    started, why = runner.try_start("scheduled")
    assert started is False
    assert "跳过" in why


def test_history_capped_at_100(initialized_client, monkeypatch):
    client, _ = initialized_client

    for i in range(105):
        runner.append_history({"version": i})

    lines = (storage.DATA_DIR / "history_signals.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 100
    assert json.loads(lines[0])["version"] == 5
    assert json.loads(lines[-1])["version"] == 104


# ---------------- 2FA 重置 ----------------

def test_reset_totp(initialized_client):
    client, secret = initialized_client

    resp = client.post("/api/admin/reset-totp", json={"code": "000000"})
    assert resp.status_code == 400

    resp = client.post("/api/admin/reset-totp", json={"code": pyotp.TOTP(secret).now()})
    assert resp.status_code == 200
    new_secret = resp.json()["new_secret"]
    assert new_secret != secret
    assert storage.get_config_value("totp_secret") == new_secret


# ---------------- 调度器与健康检查 ----------------

def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"


def test_scheduler_job_registered(client):
    from pipeline.scheduler import start_scheduler

    scheduler = start_scheduler()
    for job_id in ("30m_collection", "1d_aggregation", "morning_report"):
        assert scheduler.get_job(job_id) is not None
    job = scheduler.get_job("30m_collection")
    assert "minute" in str(job.trigger) and "*/2" in str(job.trigger)


def test_schema_endpoint(initialized_client):
    client, _ = initialized_client
    resp = client.get("/api/signals/schema")
    assert resp.status_code == 200
    assert "latest_signal.json" in resp.text
