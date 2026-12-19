"""Daily maintenance service: aggregate yesterday 30m bars into 1D."""
from datetime import datetime, timedelta, timezone
from typing import Dict


class MaintenanceService:
    def __init__(self, db, config_provider=None):
        self.db = db
        self.config_provider = config_provider or (lambda key, default=None: default)

    def aggregate_daily(self) -> Dict[str, int]:
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        start_ms = int(yesterday.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
        end_ms = int(yesterday.replace(hour=23, minute=59, second=59, microsecond=999999).timestamp() * 1000)
        symbols = self.config_provider("symbols", ["BTC/USDT", "ETH/USDT", "SOL/USDT"])
        aggregated = 0
        for symbol in symbols:
            klines = self.db.get_klines_30m(symbol, start_ms, end_ms)
            if not klines:
                continue
            rows = [[
                start_ms,
                klines[-1]["open"],
                max(k["high"] for k in klines),
                min(k["low"] for k in klines),
                klines[0]["close"],
                sum(k["volume"] for k in klines),
            ]]
            self.db.upsert_klines_1d(symbol, rows)
            aggregated += 1
        return {"aggregated_symbols": aggregated}
