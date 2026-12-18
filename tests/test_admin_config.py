import pyotp

import server
import storage
from pipeline.position_planner import DEFAULT_RULES


def test_admin_config_does_not_leak_secrets(initialized_client):
    client, _ = initialized_client
    storage.set_config_value("llm_api_key", "sk-1234567890abcdef")

    resp = client.get("/api/admin/config")
    assert resp.status_code == 200
    data = resp.json()
    assert "totp_secret" not in data
    assert "session_secret" not in data
    assert data["llm_api_key"] != "sk-1234567890abcdef"
    assert data["llm_api_key"].startswith("sk-1")
    assert data["plan_rules"]["min_adx"] == DEFAULT_RULES["min_adx"]


def test_update_config_returns_only_success(initialized_client):
    client, _ = initialized_client
    storage.set_config_value("llm_api_key", "sk-1234567890abcdef")

    resp = client.post("/api/admin/config", json={"llm_model": "test-model"})
    assert resp.status_code == 200
    assert resp.json() == {"success": True}
    assert "config" not in resp.json()


def test_plan_rules_validation_and_update(initialized_client):
    client, _ = initialized_client

    resp = client.post(
        "/api/admin/config",
        json={"plan_rules": {"min_adx": 22, "min_rr": 1.8}},
    )
    assert resp.status_code == 200
    stored = storage.get_config_value("plan_rules")
    assert stored == {"min_adx": 22.0, "min_rr": 1.8}

    bad_cases = [
        {"unknown_rule": 1},
        {"min_adx": "abc"},
        {"min_sl_dist_pct": 5, "max_sl_dist_pct": 4},
        {"min_rr": 0},
        {"max_loss_pct": 150},
        {"stale_minutes": 0},
    ]
    for rules in bad_cases:
        resp = client.post("/api/admin/config", json={"plan_rules": rules})
        assert resp.status_code == 400, (rules, resp.text)


def test_blank_or_masked_api_key_keeps_real_key(initialized_client):
    client, _ = initialized_client
    storage.set_config_value("llm_api_key", "sk-1234567890abcdef")

    client.post("/api/admin/config", json={"llm_api_key": ""})
    assert storage.get_config_value("llm_api_key") == "sk-1234567890abcdef"

    masked = client.get("/api/admin/config").json()["llm_api_key"]
    client.post("/api/admin/config", json={"llm_api_key": masked})
    assert storage.get_config_value("llm_api_key") == "sk-1234567890abcdef"


def test_test_llm_uses_saved_key_when_masked_or_blank(initialized_client, monkeypatch):
    client, _ = initialized_client
    storage.update_config({
        "llm_api_key": "sk-real-1234567890",
        "llm_base_url": "https://llm.example.com/v1",
        "llm_model": "saved-model",
    })
    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "OK"}}]}

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return FakeResponse()

    def fake_make_async_client(**kwargs):
        return FakeAsyncClient(**kwargs)

    monkeypatch.setattr(server, "make_async_client", fake_make_async_client)

    for api_key in ("", "sk-r****7890"):
        captured.clear()
        resp = client.post(
            "/api/admin/test-llm",
            json={"base_url": "", "api_key": api_key, "model": ""},
        )
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert captured["headers"]["Authorization"] == "Bearer sk-real-1234567890"
        assert captured["url"] == "https://llm.example.com/v1/chat/completions"
        assert captured["json"]["model"] == "saved-model"

    resp = client.post(
        "/api/admin/test-llm",
        json={"base_url": "ftp://bad", "api_key": "", "model": ""},
    )
    assert resp.status_code == 200
    assert resp.json()["success"] is False
    assert "http" in resp.json()["error"]


def test_session_cookie_has_secure_flag(client):
    import re

    resp = client.get("/manage-panel")
    secret = re.search(r'id="secret">([A-Z2-7]+)<', resp.text).group(1)
    resp = client.post("/api/auth/setup", json={"code": pyotp.TOTP(secret).now()})
    assert resp.status_code == 200
    cookie = resp.headers.get("set-cookie", "")
    assert "session_id=" in cookie
    assert "Secure" in cookie
    assert "HttpOnly" in cookie
