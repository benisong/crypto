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

SCHEMA_VERSION = 2


def _json_default(o):
    """numpy 标量等转原生类型"""
    if hasattr(o, "item"):
        return o.item()
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")

SCHEMA_SQL = """
-- 元数据表（追踪 schema 版本）
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 30 分钟 K 线表（主力数据，保留 30 天）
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

-- 1 日 K 线表（长期趋势，保留 90 天）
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
    realtime_json TEXT
);

-- 仓位计划（每次后端试算的输入、实时价与结果，永久保留）
CREATE TABLE IF NOT EXISTS trade_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    signal_version INTEGER,
    planner_version TEXT NOT NULL,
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
"""


class DatabaseManager:
    """单例数据库管理器，线程安全"""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls, db_path: Path):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, db_path: Path):
        if hasattr(self, "_initialized"):
            return
        self.db_path = db_path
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

    def _ensure_tables(self):
        """确保所有表存在"""
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            # 记录 schema 版本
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
        """清理过期数据（30m: 30天，1d: 90天，AI缓存: 过期）"""
        now = datetime.now(timezone.utc)
        cutoff_30d = int((now - timedelta(days=30)).timestamp() * 1000)
        cutoff_90d = int((now - timedelta(days=90)).timestamp() * 1000)
        now_iso = now.isoformat()

        with self.transaction() as conn:
            cursor = conn.cursor()

            cursor.execute("DELETE FROM klines_30m WHERE open_time < ?", (cutoff_30d,))
            deleted_30m = cursor.rowcount

            cursor.execute("DELETE FROM klines_1d WHERE open_time < ?", (cutoff_90d,))
            deleted_1d = cursor.rowcount

            cursor.execute("DELETE FROM ai_cache WHERE expires_at < ?", (now_iso,))
            deleted_cache = cursor.rowcount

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
        }

    def save_signal_snapshot(self, result: Dict[str, Any], trigger: str = "") -> None:
        """保存一次流水线的完整信号（同版本号覆盖）"""
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO signal_snapshots
                    (version, generated_at, trigger, signals_json, realtime_json)
                VALUES (?, ?, ?, ?, ?)
            """,
                (
                    int(result["version"]),
                    result["generated_at"],
                    trigger,
                    json.dumps(result.get("signals") or {}, ensure_ascii=False, default=_json_default),
                    json.dumps(result.get("realtime_status") or {}, ensure_ascii=False),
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
                    created_at, signal_version, planner_version,
                    balance, leverage, margin_pct, decision,
                    symbol, direction, entry_type, live_price, entry_price,
                    stop_loss, take_profit_1, take_profit_2, margin, qty, max_loss,
                    live_prices_json, result_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    plan["created_at"],
                    plan.get("signal_version"),
                    plan["planner_version"],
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
                    json.dumps(live_prices, ensure_ascii=False),
                    json.dumps(plan, ensure_ascii=False, default=_json_default),
                ),
            )
            return int(cur.lastrowid)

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
                    json.dumps(analysis, ensure_ascii=False),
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
                    json.dumps(report, ensure_ascii=False),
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
