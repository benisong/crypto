"""System clock adapter."""
from datetime import datetime, timezone
from typing import Optional


class SystemClock:
    def now_ms(self) -> int:
        return int(datetime.now(timezone.utc).timestamp() * 1000)

    def now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def now_utc(self) -> datetime:
        return datetime.now(timezone.utc)


class FixedClock:
    def __init__(self, iso: Optional[str] = None):
        dt = (
            datetime.fromisoformat(iso.replace("Z", "+00:00"))
            if iso
            else datetime.now(timezone.utc)
        )
        self._dt = dt

    def now_ms(self) -> int:
        return int(self._dt.timestamp() * 1000)

    def now_iso(self) -> str:
        return self._dt.isoformat().replace("+00:00", "Z")

    def now_utc(self) -> datetime:
        return self._dt
