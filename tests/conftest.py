import copy
import os
import tempfile

# 必须在导入 server/storage 之前设置，隔离测试数据目录
_TEST_DATA_DIR = tempfile.mkdtemp(prefix="crypto-signal-test-")
os.environ["CRYPTO_DATA_DIR"] = _TEST_DATA_DIR
# 旧 v3 回归测试运行在 legacy 引擎；新 v4 测试通过 create_app(mode="v4") 单独验证
os.environ.setdefault("CRYPTO_ENGINE_MODE", "legacy")

# 测试时不访问外网代理
for _var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(_var, None)

import pytest  # noqa: E402

import auth  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
from database import DatabaseManager  # noqa: E402
from pipeline.runner import DB_PATH  # noqa: E402


_DB_TABLES = (
    "trade_events",
    "trades",
    "trade_plans",
    "signal_snapshots",
    "morning_reports",
    "ai_cache",
    "klines_1d",
    "klines_30m",
)


def _reset_database():
    db = DatabaseManager(DB_PATH)
    with db.transaction() as conn:
        for table in _DB_TABLES:
            conn.execute(f"DELETE FROM {table}")


def _reset_config():
    config = storage.load_config()
    for key, value in storage.DEFAULT_CONFIG.items():
        if key in ("totp_secret", "session_secret"):
            continue
        config[key] = copy.deepcopy(value)
    config["totp_secret"] = ""
    config["plan_rules"] = {}
    storage.save_config(config)


@pytest.fixture(autouse=True)
def reset_state():
    """每个测试前清理限流记录、会话、流水线状态、数据文件与数据库表"""
    auth.login_attempts.clear()
    auth.sessions.clear()
    server.pipeline_state.update(
        {"is_running": False, "current_step": "", "last_error": None, "owner": None}
    )
    server.setup_secrets.clear()
    from pipeline import runner

    runner.maintenance_state["running"] = False

    _reset_config()
    _reset_database()

    # 清理上一轮产出的信号文件
    for name in ("latest_signal.json", "history_signals.jsonl", "refresh_meta.json"):
        path = storage.DATA_DIR / name
        if path.exists():
            path.unlink()

    yield


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    with TestClient(server.app, base_url="https://testserver") as c:
        yield c


@pytest.fixture
def initialized_client(client):
    """完成 2FA 初始化的已登录客户端"""
    import re

    import pyotp

    resp = client.get("/manage-panel")
    assert resp.status_code == 200
    match = re.search(r'id="secret">([A-Z2-7]+)<', resp.text)
    assert match, "初始化页面应展示 Base32 密钥"
    secret = match.group(1)

    code = pyotp.TOTP(secret).now()
    resp = client.post("/api/auth/setup", json={"code": code})
    assert resp.status_code == 200, resp.text
    assert storage.get_config_value("totp_secret") == secret

    return client, secret
