"""
全链路端到端测试：
纯字符串 2FA 初始化 → 登录 → 修改配置 → 异步刷新与版本号变更 → 读取 /api/signals
"""
import json
import re
import time

import pyotp

import auth
import server
import storage
from pipeline import runner


async def _fake_collection():
    """构造假数据，避免测试依赖外网"""
    def bars(base, step, n=120, volume=1000.0):
        out = []
        ts = 1_700_000_000_000
        for i in range(n):
            price = base * (1 + step) ** i
            out.append([
                ts + i * 3_600_000,
                price * 0.999,
                price * 1.002,
                price * 0.998,
                price,
                volume if i < n - 1 else volume * 2,
            ])
        return out

    market_data = {
        "BTC/USDT": {
            "symbol": "BTC/USDT",
            "success": True,
            "ohlcv_4h": bars(20000, 0.004),
            "ohlcv_1h": bars(20000, 0.002),
            "funding_rate": 0.0001,
            "open_interest": 123456.0,
            "volume_24h": 1e9,
            "last_price": 60000.0,
        },
        "ETH/USDT": {
            "symbol": "ETH/USDT",
            "success": True,
            "ohlcv_4h": bars(2000, -0.002),
            "ohlcv_1h": bars(2000, -0.001),
            "funding_rate": 0.0001,
            "open_interest": 45678.0,
            "volume_24h": 5e8,
            "last_price": 2000.0,
        },
    }
    return {
        "market_data": market_data,
        "intelligence": {
            "fed_macro": [{"title": "FOMC holds rates", "tag": "[FED]", "link": "", "published": ""}],
            "wall_street": [{"title": "ETF inflows", "tag": "[ETF]", "link": "", "published": ""}],
            "crypto_giants": [{"title": "SEC approves", "tag": "[SEC]", "link": "", "published": ""}],
            "custom": [],
        },
        "fear_greed_index": {
            "today": {"value": 55, "classification": "Greed", "timestamp": "0"},
            "yesterday": {"value": 50, "classification": "Neutral"},
        },
        "collected_at": "2026-01-01T00:00:00Z",
    }


async def _fake_briefing(intelligence, fear_greed, signals):
    return {
        "enabled": True,
        "macro_and_fed": "美联储维持利率不变",
        "wall_street_flow": "ETF 资金净流入",
        "crypto_giants": "MicroStrategy 继续增持",
        "market_sentiment_label": "贪婪",
        "coins": {s: f"{s} 分析" for s in signals},
    }


def _patch_pipeline(monkeypatch):
    monkeypatch.setattr(runner, "run_collection", _fake_collection)
    monkeypatch.setattr(runner, "generate_briefing", _fake_briefing)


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


def test_config_file_permissions():
    import os

    mode = oct(os.stat(storage.CONFIG_FILE).st_mode & 0o777)
    assert mode == "0o600"


# ---------------- 异步刷新与版本号 ----------------

def test_async_refresh_and_version_bump(initialized_client, monkeypatch):
    client, _ = initialized_client
    _patch_pipeline(monkeypatch)

    assert client.get("/api/signals/status").json()["latest_version"] == 0

    resp = client.post("/api/signals/refresh")
    assert resp.status_code == 202

    # 等待后台线程完成
    deadline = time.time() + 30
    while time.time() < deadline:
        status = client.get("/api/signals/status").json()
        if not status["is_running"] and status["latest_version"] >= 1:
            break
        time.sleep(0.1)

    status = client.get("/api/signals/status").json()
    assert status["is_running"] is False
    assert status["latest_version"] == 1
    assert status["last_error"] is None

    data = client.get("/api/signals").json()
    assert data["version"] == 1
    assert "generated_at" in data
    assert "BTC/USDT" in data["signals"]
    assert data["signals"]["BTC/USDT"]["total_score"] != 0
    assert data["briefing"]["macro_and_fed"]

    # 第二次刷新 → 版本递增
    resp = client.post("/api/signals/refresh")
    assert resp.status_code == 202

    deadline = time.time() + 30
    while time.time() < deadline:
        status = client.get("/api/signals/status").json()
        if not status["is_running"] and status["latest_version"] >= 2:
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
    _patch_pipeline(monkeypatch)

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
    job = scheduler.get_job("signal_pipeline")
    assert job is not None
    assert "minute" in str(job.trigger) and "*/2" in str(job.trigger)


def test_schema_endpoint(initialized_client):
    client, _ = initialized_client
    resp = client.get("/api/signals/schema")
    assert resp.status_code == 200
    assert "latest_signal.json" in resp.text
