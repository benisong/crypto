"""
SQLite 数据库层：线程安全、事务封装、自动迁移
"""
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
import json
import logging

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 6


def _json_default(o):
    """numpy 标量等转原生类型"""
    if hasattr(o, "item"):
        return o.item()
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")


def _json_dumps(obj: Any, **kwargs) -> str:
    from json_utils import sanitize_json

    kwargs.setdefault("ensure_ascii", False)
    kwargs.setdefault("default", _json_default)
    kwargs["allow_nan"] = False
    return json.dumps(sanitize_json(obj), **kwargs)

SCHEMA_SQL = """
-- 元数据表（追踪 schema 版本）
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 30 分钟 K 线表（主力数据，保留 90 天）
CREATE TABLE IF NOT EXISTS klines_30m (
    symbol TEXT NOT NULL,
    open_time INTEGER NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL,
    close_time INTEGER NOT NULL,
    quote_volume REAL,
    trades INTEGER,
    taker_buy_base REAL,
    taker_buy_quote REAL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (symbol, open_time)
);
CREATE INDEX IF NOT EXISTS idx_klines_30m_symbol_time
    ON klines_30m(symbol, open_time DESC);

-- 1 日 K 线表（长期趋势，保留 1095 天）
CREATE TABLE IF NOT EXISTS klines_1d (
    symbol TEXT NOT NULL,
    open_time INTEGER NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL,
    close_time INTEGER NOT NULL,
    quote_volume REAL,
    trades INTEGER,
    taker_buy_base REAL,
    taker_buy_quote REAL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (symbol, open_time)
);
CREATE INDEX IF NOT EXISTS idx_klines_1d_symbol_time
    ON klines_1d(symbol, open_time DESC);

-- AI 分析缓存表（1 小时 TTL）
CREATE TABLE IF NOT EXISTS ai_cache (
    cache_key TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    period TEXT NOT NULL,
    date_range_hash TEXT NOT NULL,
    analysis_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_cache_expires
    ON ai_cache(expires_at);

-- 早报表（每日 00:00 UTC 生成一次）
CREATE TABLE IF NOT EXISTS morning_reports (
    report_date TEXT PRIMARY KEY,
    generated_at TEXT NOT NULL,
    report_json TEXT NOT NULL,
    market_sentiment TEXT,
    fear_greed_index INTEGER
);

-- 信号快照（每次流水线产出的完整信号，永久保留，用于复盘）
CREATE TABLE IF NOT EXISTS signal_snapshots (
    version INTEGER PRIMARY KEY,
    generated_at TEXT NOT NULL,
    trigger TEXT,
    signals_json TEXT NOT NULL,
    realtime_json TEXT,
    result_json TEXT
);

-- 仓位计划（每次后端试算的输入、实时价与结果，永久保留）
CREATE TABLE IF NOT EXISTS trade_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    signal_version INTEGER,
    planner_version TEXT NOT NULL,
    strategy_mode TEXT NOT NULL DEFAULT '4h',
    balance REAL NOT NULL,
    leverage REAL NOT NULL,
    margin_pct REAL NOT NULL,
    decision TEXT NOT NULL,
    symbol TEXT,
    direction TEXT,
    entry_type TEXT,
    live_price REAL,
    entry_price REAL,
    stop_loss REAL,
    take_profit_1 REAL,
    take_profit_2 REAL,
    margin REAL,
    qty REAL,
    max_loss REAL,
    live_prices_json TEXT,
    result_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trade_plans_created ON trade_plans(created_at);
CREATE INDEX IF NOT EXISTS idx_trade_plans_symbol ON trade_plans(symbol);

-- 实盘交易（可关联某次仓位计划，也可手动录入）；状态由 trade_events 推导后缓存在此
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    leverage REAL,
    status TEXT NOT NULL,
    planned_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    state_json TEXT NOT NULL,
    deviation_json TEXT,
    note TEXT,
    sim_status TEXT,
    sim_checked_at TEXT,
    sim_r REAL,
    sim_exit_price REAL,
    auto_closed INTEGER NOT NULL DEFAULT 0,
    auto_closed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);

-- 交易事件流（只追加；开仓/加仓/减仓/平仓/改止损止盈/费用/备注）
CREATE TABLE IF NOT EXISTS trade_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    type TEXT NOT NULL,
    event_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(trade_id, seq)
);

-- 新闻全文本地缓存（保留 30 天）
CREATE TABLE IF NOT EXISTS news_articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url_hash TEXT NOT NULL UNIQUE,
    link TEXT NOT NULL,
    final_url TEXT,
    title TEXT,
    source_tag TEXT,
    category TEXT,
    published TEXT,
    content_text TEXT,
    fetched_at TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_news_articles_fetched ON news_articles(fetched_at);

-- 衍生品快照（资金费率/OI/多空比，测试版）
CREATE TABLE IF NOT EXISTS derivative_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    exchange TEXT,
    ts TEXT NOT NULL,
    funding_rate REAL,
    funding_rate_pct REAL,
    open_interest REAL,
    open_interest_change_pct REAL,
    long_short_ratio REAL,
    long_short_ratio_change_pct REAL,
    available INTEGER NOT NULL DEFAULT 0,
    errors_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_derivative_snapshots_symbol_ts
    ON derivative_snapshots(symbol, ts);

-- AI 分析后台队列
CREATE TABLE IF NOT EXISTS ai_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version INTEGER NOT NULL,
    mode TEXT NOT NULL,
    symbol TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    result_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    UNIQUE(version, mode, symbol)
);
CREATE INDEX IF NOT EXISTS idx_ai_jobs_version_status
    ON ai_jobs(version, mode, status);

-- 回测缓存（30 分钟 TTL）
CREATE TABLE IF NOT EXISTS backtest_cache (
    cache_key TEXT PRIMARY KEY,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_backtest_cache_expires
    ON backtest_cache(expires_at);
"""


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(row["name"] == column for row in rows)


def _migrate_v4(conn: sqlite3.Connection):
    if not _column_exists(conn, "signal_snapshots", "result_json"):
        conn.execute("ALTER TABLE signal_snapshots ADD COLUMN result_json TEXT")


def _migrate_v5(conn: sqlite3.Connection):
    if not _column_exists(conn, "trade_plans", "strategy_mode"):
        conn.execute(
            "ALTER TABLE trade_plans ADD COLUMN strategy_mode TEXT NOT NULL DEFAULT '4h'"
        )


def _migrate_v6(conn: sqlite3.Connection):
    trade_cols = [
        ("sim_status", "TEXT"),
        ("sim_checked_at", "TEXT"),
        ("sim_r", "REAL"),
        ("sim_exit_price", "REAL"),
        ("auto_closed", "INTEGER NOT NULL DEFAULT 0"),
        ("auto_closed_at", "TEXT"),
    ]
    for name, ddl in trade_cols:
        if not _column_exists(conn, "trades", name):
            conn.execute(f"ALTER TABLE trades ADD COLUMN {name} {ddl}")


MIGRATIONS = [
    (4, _migrate_v4),
    (5, _migrate_v5),
    (6, _migrate_v6),
]


class DatabaseManager:
    """按数据库路径隔离的数据库管理器，线程安全"""

    _instances: Dict[Path, "DatabaseManager"] = {}
    _lock = threading.Lock()

    def __new__(cls, db_path: Path):
        key = Path(db_path).resolve()
        instance = cls._instances.get(key)
        if instance is not None:
            return instance
        with cls._lock:
            instance = cls._instances.get(key)
            if instance is None:
                instance = super().__new__(cls)
                instance._initialized = False
                cls._instances[key] = instance
        return instance

    def __init__(self, db_path: Path):
        if getattr(self, "_initialized", False):
            return
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._initialized = True
        self._ensure_tables()

    @property
    def conn(self) -> sqlite3.Connection:
        """线程局部连接"""
        if not hasattr(self._local, "connection"):
            self._local.connection = sqlite3.connect(
                self.db_path, check_same_thread=False, timeout=30.0
            )
            self._local.connection.row_factory = sqlite3.Row
            # 启用 WAL 模式提升并发性能
            self._local.connection.execute("PRAGMA journal_mode=WAL")
            self._local.connection.execute("PRAGMA synchronous=NORMAL")
        return self._local.connection

    @contextmanager
    def transaction(self):
        """事务上下文管理器"""
        conn = self.conn
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def close(self):
        """释放当前线程的连接"""
        conn = getattr(self._local, "connection", None)
        if conn is not None:
            conn.close()
            del self._local.connection

    @contextmanager
    def immediate_transaction(self):
        """BEGIN IMMEDIATE 事务：用于需要串行化的写操作（如事件序号分配）"""
        conn = self.conn
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def _ensure_tables(self):
        """确保所有表存在并应用版本化迁移"""
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)

            row = conn.execute(
                "SELECT value FROM metadata WHERE key = ?", ("db_version",)
            ).fetchone()
            current_version = int(row["value"]) if row else 0

            for version, migration in MIGRATIONS:
                if version > current_version:
                    migration(conn)
                    current_version = version

            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """
                INSERT OR REPLACE INTO metadata (key, value, updated_at)
                VALUES (?, ?, ?)
            """,
                ("db_version", str(SCHEMA_VERSION), now),
            )
        logger.info(f"[数据库] 表结构初始化完成，版本: {SCHEMA_VERSION}")

    def upsert_klines_30m(self, symbol: str, klines: List[List]) -> int:
        """批量 UPSERT 30m K线，返回插入/更新行数"""
        if not klines:
            return 0

        with self.transaction() as conn:
            cursor = conn.cursor()
            now = datetime.now(timezone.utc).isoformat()

            # OHLCV 格式：[timestamp, open, high, low, close, volume, ...]
            rows = []
            for k in klines:
                rows.append(
                    (
                        symbol,
                        k[0],  # open_time
                        k[1],  # open
                        k[2],  # high
                        k[3],  # low
                        k[4],  # close
                        k[5],  # volume
                        k[0] + 30 * 60 * 1000 - 1,  # close_time
                        k[5] * k[4] if len(k) > 5 else None,  # quote_volume
                        None,  # trades
                        None,  # taker_buy_base
                        None,  # taker_buy_quote
                        now,
                    )
                )

            cursor.executemany(
                """
                INSERT OR REPLACE INTO klines_30m (
                    symbol, open_time, open, high, low, close, volume,
                    close_time, quote_volume, trades,
                    taker_buy_base, taker_buy_quote, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                rows,
            )
            return cursor.rowcount

    def upsert_klines_1d(self, symbol: str, klines: List[List]) -> int:
        """批量 UPSERT 1d K线"""
        if not klines:
            return 0

        with self.transaction() as conn:
            cursor = conn.cursor()
            now = datetime.now(timezone.utc).isoformat()

            rows = []
            for k in klines:
                rows.append(
                    (
                        symbol,
                        k[0],  # open_time
                        k[1],  # open
                        k[2],  # high
                        k[3],  # low
                        k[4],  # close
                        k[5],  # volume
                        k[0] + 24 * 3600 * 1000 - 1,  # close_time
                        k[5] * k[4] if len(k) > 5 else None,
                        None,
                        None,
                        None,
                        now,
                    )
                )

            cursor.executemany(
                """
                INSERT OR REPLACE INTO klines_1d (
                    symbol, open_time, open, high, low, close, volume,
                    close_time, quote_volume, trades,
                    taker_buy_base, taker_buy_quote, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                rows,
            )
            return cursor.rowcount

    def get_klines_30m(
        self, symbol: str, start_time: int, end_time: int, limit: Optional[int] = None
    ) -> List[Dict]:
        """查询 30m K线（按时间倒序）"""
        query = """
            SELECT * FROM klines_30m
            WHERE symbol = ? AND open_time >= ? AND open_time <= ?
            ORDER BY open_time DESC
        """
        if limit:
            query += f" LIMIT {limit}"

        cursor = self.conn.cursor()
        cursor.execute(query, (symbol, start_time, end_time))
        return [dict(row) for row in cursor.fetchall()]

    def get_klines_1d(
        self, symbol: str, start_time: int, end_time: int, limit: Optional[int] = None
    ) -> List[Dict]:
        """查询 1d K线（按时间倒序）"""
        query = """
            SELECT * FROM klines_1d
            WHERE symbol = ? AND open_time >= ? AND open_time <= ?
            ORDER BY open_time DESC
        """
        if limit:
            query += f" LIMIT {limit}"

        cursor = self.conn.cursor()
        cursor.execute(query, (symbol, start_time, end_time))
        return [dict(row) for row in cursor.fetchall()]

    def cleanup_expired_data(self) -> Dict[str, int]:
        """清理过期数据（30m: 90天，1d: 1095天，新闻全文: 30天，AI缓存与回测缓存: 过期）"""
        now = datetime.now(timezone.utc)
        cutoff_30d = int((now - timedelta(days=90)).timestamp() * 1000)
        cutoff_1095d = int((now - timedelta(days=1095)).timestamp() * 1000)
        now_iso = now.isoformat()
        cutoff_articles_iso = (now - timedelta(days=30)).isoformat()

        with self.transaction() as conn:
            cursor = conn.cursor()

            cursor.execute("DELETE FROM klines_30m WHERE open_time < ?", (cutoff_30d,))
            deleted_30m = cursor.rowcount

            cursor.execute("DELETE FROM klines_1d WHERE open_time < ?", (cutoff_1095d,))
            deleted_1d = cursor.rowcount

            cursor.execute("DELETE FROM ai_cache WHERE expires_at < ?", (now_iso,))
            deleted_cache = cursor.rowcount

            cursor.execute("DELETE FROM backtest_cache WHERE expires_at < ?", (now_iso,))

            cursor.execute("DELETE FROM news_articles WHERE fetched_at < ?", (cutoff_articles_iso,))
            deleted_articles = cursor.rowcount

        # VACUUM 必须在事务之外执行：SQLite 禁止在事务内 VACUUM
        # (原代码把 VACUUM 放在 transaction 块内 -> "cannot VACUUM from within a transaction")
        # 且 VACUUM 属可选维护操作，失败不应中断流水线。
        try:
            self.conn.execute("VACUUM")
        except Exception as e:
            logger.warning(f"[清理] VACUUM 跳过: {e}")

        return {
            "klines_30m_deleted": deleted_30m,
            "klines_1d_deleted": deleted_1d,
            "ai_cache_expired": deleted_cache,
            "news_articles_deleted": deleted_articles,
        }

    def get_max_signal_version(self) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS v FROM signal_snapshots"
        ).fetchone()
        return int(row["v"]) if row else 0

    def save_signal_snapshot(self, result: Dict[str, Any], trigger: str = "") -> None:
        """保存一次流水线的完整信号（同版本号覆盖）"""
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO signal_snapshots
                    (version, generated_at, trigger, signals_json, realtime_json, result_json)
                VALUES (?, ?, ?, ?, ?, ?)
            """,
                (
                    int(result["version"]),
                    result["generated_at"],
                    trigger,
                    _json_dumps(result.get("signals") or {}),
                    _json_dumps(result.get("realtime_status") or {}),
                    _json_dumps(result),
                ),
            )

    def insert_trade_plan(self, plan: Dict[str, Any], live_prices: Dict[str, Any]) -> int:
        """保存一次仓位试算，返回 plan id"""
        best = plan.get("best") or {}
        inp = plan["inputs"]
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO trade_plans (
                    created_at, signal_version, planner_version, strategy_mode,
                    balance, leverage, margin_pct, decision,
                    symbol, direction, entry_type, live_price, entry_price,
                    stop_loss, take_profit_1, take_profit_2, margin, qty, max_loss,
                    live_prices_json, result_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    plan["created_at"],
                    plan.get("signal_version"),
                    plan["planner_version"],
                    plan.get("strategy_mode", "4h"),
                    inp["balance"],
                    inp["leverage"],
                    inp["margin_pct"],
                    plan["decision"],
                    best.get("symbol"),
                    best.get("direction"),
                    best.get("entry_type"),
                    best.get("live_price"),
                    best.get("entry_price"),
                    best.get("stop_loss"),
                    best.get("take_profit_1"),
                    best.get("take_profit_2"),
                    best.get("margin"),
                    best.get("qty"),
                    best.get("max_loss"),
                    _json_dumps(live_prices),
                    _json_dumps(plan),
                ),
            )
            plan_id = int(cur.lastrowid)
            plan_with_id = {**plan, "plan_id": plan_id}
            conn.execute(
                "UPDATE trade_plans SET result_json = ? WHERE id = ?",
                (
                    _json_dumps(plan_with_id),
                    plan_id,
                ),
            )
            return plan_id

    # ---------- 实盘交易 ----------

    def get_trade_plan(self, plan_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM trade_plans WHERE id = ?", (plan_id,)).fetchone()
        return dict(row) if row else None

    def get_trade_events(self, trade_id: int) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT seq, event_json, created_at FROM trade_events WHERE trade_id = ? ORDER BY seq",
            (trade_id,),
        ).fetchall()
        return [{**json.loads(r["event_json"]), "seq": r["seq"], "recorded_at": r["created_at"]} for r in rows]

    def create_trade(
        self, plan_id: Optional[int], symbol: str, direction: str, leverage: Optional[float],
        note: Optional[str], planned: Dict[str, Any], first_event: Dict[str, Any], state: Dict[str, Any],
        dev: Dict[str, Any], now: str,
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO trades (plan_id, symbol, direction, leverage, status, planned_json,
                    created_at, updated_at, state_json, deviation_json, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (                 plan_id, symbol, direction, leverage, state["status"],
                 _json_dumps(planned), now, now,
                 _json_dumps(state), _json_dumps(dev), note),
            )
            trade_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO trade_events (trade_id, seq, type, event_json, created_at) VALUES (?, 1, ?, ?, ?)",
                (trade_id, first_event["type"], _json_dumps(first_event), now),
            )
            return trade_id

    def append_trade_event(
        self, trade_id: int, event: Dict[str, Any], state: Dict[str, Any],
        dev: Dict[str, Any], now: str,
    ) -> int:
        with self.immediate_transaction() as conn:
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM trade_events WHERE trade_id = ?", (trade_id,)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO trade_events (trade_id, seq, type, event_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (trade_id, seq, event["type"], _json_dumps(event), now),
            )
            conn.execute(
                "UPDATE trades SET status = ?, updated_at = ?, state_json = ?, deviation_json = ? WHERE id = ?",
                (state["status"], now, _json_dumps(state), _json_dumps(dev), trade_id),
            )
            return int(seq)

    def get_trade(self, trade_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
        return self._trade_row(row) if row else None

    def list_trades(self, status: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        q, args = "SELECT * FROM trades", []
        if status:
            q += " WHERE status = ?"
            args.append(status)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        return [self._trade_row(r) for r in self.conn.execute(q, args).fetchall()]

    def list_open_trades(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM trades WHERE status = 'open' ORDER BY id"
        ).fetchall()
        return [self._trade_row(r) for r in rows]

    def update_trade_sim(
        self,
        trade_id: int,
        sim_status: str,
        checked_at: str,
        sim_r: Optional[float] = None,
        sim_exit_price: Optional[float] = None,
        auto_closed: bool = False,
        auto_closed_at: Optional[str] = None,
    ) -> None:
        """保存自动试算结果（不改变用户手动交易字段，自动平仓的 status 由事件流更新）。"""
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE trades SET sim_status = ?, sim_checked_at = ?, sim_r = ?,
                    sim_exit_price = ?, auto_closed = ?, auto_closed_at = ?
                WHERE id = ?
                """,
                (
                    sim_status,
                    checked_at,
                    sim_r,
                    sim_exit_price,
                    1 if auto_closed else 0,
                    auto_closed_at,
                    trade_id,
                ),
            )

    @staticmethod
    def _trade_row(row) -> Dict[str, Any]:
        d = dict(row)
        d["state"] = json.loads(d.pop("state_json"))
        d["deviation"] = json.loads(d.pop("deviation_json") or "{}")
        d["planned"] = json.loads(d.pop("planned_json") or "{}")
        return d

    def get_database_size(self) -> int:
        """返回数据库文件大小（字节）"""
        return self.db_path.stat().st_size if self.db_path.exists() else 0

    def set_ai_cache(
        self, cache_key: str, symbol: str, period: str, date_range_hash: str, analysis: Dict
    ):
        """存储 AI 分析结果到缓存（1 小时 TTL）"""
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=1)

        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO ai_cache (
                    cache_key, symbol, period, date_range_hash,
                    analysis_json, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    cache_key,
                    symbol,
                    period,
                    date_range_hash,
                    _json_dumps(analysis),
                    now.isoformat(),
                    expires_at.isoformat(),
                ),
            )

    def get_ai_cache(self, cache_key: str) -> Optional[Dict]:
        """从缓存获取 AI 分析结果"""
        query = """
            SELECT analysis_json, expires_at
            FROM ai_cache
            WHERE cache_key = ?
        """
        cursor = self.conn.cursor()
        cursor.execute(query, (cache_key,))
        row = cursor.fetchone()

        if not row:
            return None

        # 检查是否过期
        expires_at = datetime.fromisoformat(row["expires_at"])
        if datetime.now(timezone.utc) > expires_at:
            # 清理过期缓存
            self.conn.execute("DELETE FROM ai_cache WHERE cache_key = ?", (cache_key,))
            self.conn.commit()
            return None

        return json.loads(row["analysis_json"])

    def set_morning_report(self, report_date: str, report: Dict):
        """存储早报"""
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO morning_reports (
                    report_date, generated_at, report_json,
                    market_sentiment, fear_greed_index
                ) VALUES (?, ?, ?, ?, ?)
            """,
                (
                    report_date,
                    datetime.now(timezone.utc).isoformat(),
                    _json_dumps(report),
                    report.get("market_sentiment_label"),
                    report.get("fear_greed_index"),
                ),
            )

    def get_morning_report(self, report_date: str) -> Optional[Dict]:
        """获取早报"""
        cursor = self.conn.cursor()
        cursor.execute(
            "SELECT report_json FROM morning_reports WHERE report_date = ?",
            (report_date,),
        )
        row = cursor.fetchone()

        if not row:
            return None

        return json.loads(row["report_json"])
