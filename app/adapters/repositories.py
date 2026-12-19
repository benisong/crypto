"""SQLite repository adapters for v4 features."""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.domain.models import AIJob, DerivativeSnapshot


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class SqliteDerivativeRepository:
    def __init__(self, db):
        self.db = db

    def save(self, snapshot: DerivativeSnapshot) -> None:
        import json

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO derivative_snapshots (
                    symbol, exchange, ts, funding_rate, funding_rate_pct,
                    open_interest, open_interest_change_pct,
                    long_short_ratio, long_short_ratio_change_pct,
                    available, errors_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.symbol,
                    snapshot.exchange,
                    snapshot.ts or _now_iso(),
                    snapshot.funding_rate,
                    snapshot.funding_rate_pct,
                    snapshot.open_interest,
                    snapshot.open_interest_change_pct,
                    snapshot.long_short_ratio,
                    snapshot.long_short_ratio_change_pct,
                    1 if snapshot.available else 0,
                    json.dumps(snapshot.errors, ensure_ascii=False),
                    _now_iso(),
                ),
            )

    def latest_open_interest(
        self, symbol: str, exchange: Optional[str] = None
    ) -> Optional[float]:
        if exchange:
            row = self.db.conn.execute(
                "SELECT open_interest FROM derivative_snapshots WHERE symbol=? AND exchange=? "
                "AND open_interest IS NOT NULL ORDER BY id DESC LIMIT 1",
                (symbol, exchange),
            ).fetchone()
        else:
            row = self.db.conn.execute(
                "SELECT open_interest FROM derivative_snapshots WHERE symbol=? "
                "AND open_interest IS NOT NULL ORDER BY id DESC LIMIT 1",
                (symbol,),
            ).fetchone()
        return float(row["open_interest"]) if row and row["open_interest"] is not None else None


class SqliteAIJobRepository:
    def __init__(self, db):
        self.db = db

    def enqueue_jobs(self, version: int, jobs: List[tuple]) -> None:
        """jobs: ordered list of (mode, symbol)."""
        now = _now_iso()
        with self.db.transaction() as conn:
            for mode, symbol in jobs:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO ai_jobs
                        (version, mode, symbol, status, created_at, updated_at)
                    VALUES (?, ?, ?, 'pending', ?, ?)
                    """,
                    (version, mode, symbol, now, now),
                )

    def mark_superseded_before(self, version: int) -> int:
        now = _now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE ai_jobs
                SET status='error', error='superseded_by_new_version', updated_at=?
                WHERE version < ? AND status IN ('pending', 'running')
                """,
                (now, version),
            )
            return cur.rowcount

    def reset_unfinished_on_startup(self) -> int:
        now = _now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE ai_jobs
                SET status='error', error='interrupted_by_restart', updated_at=?
                WHERE status IN ('pending', 'running')
                """,
                (now,),
            )
            return cur.rowcount

    def claim_next(self) -> Optional[Dict[str, Any]]:
        now = _now_iso()
        with self.db.transaction() as conn:
            conn.execute("BEGIN IMMEDIATE") if not conn.in_transaction else None
            row = conn.execute(
                """
                SELECT * FROM ai_jobs
                WHERE status='pending'
                ORDER BY version DESC,
                         CASE mode WHEN '4h' THEN 0 ELSE 1 END,
                         id ASC
                LIMIT 1
                """
            ).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE ai_jobs SET status='running', started_at=?, updated_at=? WHERE id=?",
                (now, now, row["id"]),
            )
            data = dict(row)
            data["status"] = "running"
            data["started_at"] = now
            return data

    def mark_done(self, job_id: int, result: Dict[str, Any]) -> None:
        import json

        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE ai_jobs SET status='done', result_json=?, error=NULL, updated_at=? WHERE id=?",
                (json.dumps(result, ensure_ascii=False, default=str), _now_iso(), job_id),
            )

    def mark_error(self, job_id: int, error: str) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE ai_jobs SET status='error', error=?, updated_at=? WHERE id=?",
                (str(error)[:500], _now_iso(), job_id),
            )

    def summary(self) -> Dict[str, Any]:
        counts = {"pending": 0, "running": 0, "done": 0, "error": 0}
        rows = self.db.conn.execute(
            "SELECT status, COUNT(*) AS c FROM ai_jobs GROUP BY status"
        ).fetchall()
        for row in rows:
            if row["status"] in counts:
                counts[row["status"]] = int(row["c"])
        current = self.db.conn.execute(
            "SELECT version, mode, symbol FROM ai_jobs WHERE status='running' ORDER BY id LIMIT 1"
        ).fetchone()
        return {
            **counts,
            "current": dict(current) if current else None,
        }

    def status_map(self, version: int) -> Dict[str, Dict[str, str]]:
        """返回 {mode: {symbol: status}}"""
        rows = self.db.conn.execute(
            "SELECT mode, symbol, status FROM ai_jobs WHERE version = ?", (version,)
        ).fetchall()
        result: Dict[str, Dict[str, str]] = {"4h": {}, "1h": {}}
        for row in rows:
            result.setdefault(row["mode"], {})[row["symbol"]] = row["status"]
        return result


class SqliteBacktestRepository:
    def __init__(self, db):
        self.db = db

    def get_plan(self, plan_id: int) -> Optional[Dict[str, Any]]:
        import json

        row = self.db.get_trade_plan(plan_id)
        if not row:
            return None
        result = json.loads(row["result_json"]) if row.get("result_json") else {}
        return {"row": row, "result": result}

    def list_saved_plans(self, start_iso: str, end_iso: str) -> List[Dict[str, Any]]:
        import json

        rows = self.db.conn.execute(
            """
            SELECT p.id, p.created_at, p.signal_version, p.strategy_mode,
                   p.symbol AS plan_symbol, p.direction, p.entry_type,
                   p.entry_price, p.stop_loss, p.take_profit_1, p.take_profit_2,
                   p.result_json, t.symbol AS trade_symbol, t.id AS trade_id
            FROM trade_plans p
            JOIN trades t ON t.plan_id = p.id
            WHERE p.decision = 'trade' AND p.created_at >= ? AND p.created_at < ?
            ORDER BY p.created_at DESC, p.id DESC
            """,
            (start_iso, end_iso),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["symbol"] = item.get("trade_symbol") or item.get("plan_symbol")
            item["result"] = json.loads(item.pop("result_json") or "{}")
            result.append(item)
        return result

    def get_cached(self, cache_key: str, now_iso: str) -> Optional[Dict[str, Any]]:
        import json

        row = self.db.conn.execute(
            "SELECT result_json, expires_at FROM backtest_cache WHERE cache_key=? AND expires_at > ?",
            (cache_key, now_iso),
        ).fetchone()
        if not row:
            return None
        return {"result": json.loads(row["result_json"]), "expires_at": row["expires_at"]}

    def set_cache(
        self, cache_key: str, result: Dict[str, Any], created_at: str, expires_at: str
    ) -> None:
        import json

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO backtest_cache (cache_key, result_json, created_at, expires_at)
                VALUES (?, ?, ?, ?)
                """,
                (cache_key, json.dumps(result, ensure_ascii=False, default=str), created_at, expires_at),
            )
