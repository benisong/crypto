"""Compatibility entry: preserves `news:app` while delegating to OOD app factory."""
import sys

from app.bootstrap import create_app

app = create_app(include_news=True)

if getattr(app.state, "active_engine", "legacy") == "legacy":
    from app.legacy import news_v3 as _legacy_news

    sys.modules[__name__] = _legacy_news
