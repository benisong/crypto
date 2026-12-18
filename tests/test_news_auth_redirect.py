"""2FA 未登录访问 /news 后，登录/初始化成功应回到之前访问的页面。"""
import re
from urllib.parse import parse_qs, urlsplit

import pyotp

import news  # noqa: F401  注册 /news 路由


def test_unauthenticated_news_redirects_to_manage_panel_with_next(client):
    r = client.get("/news", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/manage-panel?next=/news"


def test_news_preserves_query_string_in_next(client):
    r = client.get("/news?tab=plans&x=1", follow_redirects=False)
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("/manage-panel?next=")
    qs = parse_qs(urlsplit(loc).query)
    assert qs["next"] == ["/news?tab=plans&x=1"]


def test_setup_after_news_redirect_returns_to_news(client):
    r = client.get("/news", follow_redirects=False)
    assert r.status_code == 303

    r = client.get(r.headers["location"])
    assert r.status_code == 200
    match = re.search(r'id="secret">([A-Z2-7]+)<', r.text)
    assert match, "初始化页应展示 Base32 密钥"
    secret = match.group(1)

    resp = client.post("/api/auth/setup", json={"code": pyotp.TOTP(secret).now()})
    assert resp.status_code == 200, resp.text

    r = client.get("/manage-panel?next=/news", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/news"

    r = client.get("/news", follow_redirects=False)
    assert r.status_code == 200
    assert "我的下单记录" in r.text


def test_authenticated_news_is_served(initialized_client):
    client, _ = initialized_client
    r = client.get("/news", follow_redirects=False)
    assert r.status_code == 200
    assert "我的下单记录" in r.text
    assert "/manage-panel?next=/news" in r.text


def test_manage_panel_next_news_redirects_after_login(initialized_client):
    client, _ = initialized_client
    r = client.get("/manage-panel?next=/news", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/news"
