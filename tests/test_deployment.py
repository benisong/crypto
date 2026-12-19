from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_docker_compose_and_dockerfile_configuration():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "127.0.0.1:8000:8000" in compose
    assert "${HOME}/crypto-signal-data:/app/data" in compose
    assert not (ROOT / "docker-compose.override.yml").exists()

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert '"news:app"' in dockerfile

    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    for item in ("data/", ".git", "app.log", "tests/"):
        assert item in ignore.splitlines()


def test_deploy_script_fails_when_health_check_timeout():
    script = (ROOT / "deploy.sh").read_text(encoding="utf-8")
    assert "READY=0" in script
    assert "logs --tail=80" in script
    assert "exit 1" in script
    assert "LEGACY_DATA_DIR" in script
    assert "config_has_totp" in script
    assert "${DATA_DIR}.bak" in script


def test_news_page_has_frontend_safety_and_state_helpers():
    legacy_html = (ROOT / "app" / "legacy" / "news_v3.py").read_text(encoding="utf-8")
    assert "function safeUrl" in legacy_html
    assert "safeUrl(it.link)" in legacy_html
    assert "function resetTransientState" in legacy_html
    assert 's.status==="stale_data"' in legacy_html
    assert "resp.warning" in legacy_html

    v4_js = (ROOT / "app" / "interfaces" / "web" / "news" / "static" / "news.js").read_text(encoding="utf-8")
    assert "strategies" in v4_js and "/api/plans/compute" in v4_js
    assert (ROOT / "app" / "interfaces" / "web" / "news" / "news.html").exists()
    assert (ROOT / "app" / "interfaces" / "web" / "news" / "static" / "news.css").exists()
