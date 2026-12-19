import ast
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_DOMAIN = {
    "fastapi", "starlette", "pydantic", "sqlite3", "ccxt", "httpx", "requests",
    "apscheduler", "server", "news", "storage", "database",
}


def test_domain_layer_has_no_infrastructure_imports():
    for path in (ROOT / "app" / "domain").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in FORBIDDEN_DOMAIN, f"{path} imports forbidden {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root not in FORBIDDEN_DOMAIN, f"{path} imports forbidden {node.module}"


def test_entry_shells_are_thin():
    for name in ("server.py", "news.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "create_app" in text
        assert "@app." not in text
        assert len(text.splitlines()) < 40


def test_bootstrap_switches_engine_and_auto_falls_back(monkeypatch):
    from app import bootstrap

    legacy = bootstrap.create_app(include_news=False, mode="legacy")
    assert legacy.state.active_engine == "legacy"
    v4 = bootstrap.create_app(include_news=False, mode="v4")
    assert v4.state.active_engine == "v4"

    def broken(include_news):
        raise RuntimeError("boom")

    monkeypatch.setattr(bootstrap, "_build_v4_app", broken)
    app = bootstrap.create_app(include_news=False, mode="auto")
    assert app.state.active_engine == "legacy"
