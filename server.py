"""Compatibility entry: preserves `server:app` while delegating to OOD app factory."""
import sys

from app.bootstrap import create_app

app = create_app(include_news=False)

if getattr(app.state, "active_engine", "legacy") == "legacy":
    from app.legacy import server_v3 as _legacy

    sys.modules[__name__] = _legacy
