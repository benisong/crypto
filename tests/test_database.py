import sqlite3

import pytest

from database import SCHEMA_VERSION, DatabaseManager


def test_database_instances_are_isolated_by_path(tmp_path):
    db_a = DatabaseManager(tmp_path / "a.db")
    db_b = DatabaseManager(tmp_path / "b.db")
    try:
        assert db_a is not db_b
        db_a.upsert_klines_30m("BTC/USDT", [[1_700_000_000_000, 1, 2, 0.5, 1.5, 10]])
        assert len(db_a.get_klines_30m("BTC/USDT", 0, 2_000_000_000_000)) == 1
        assert db_b.get_klines_30m("BTC/USDT", 0, 2_000_000_000_000) == []
        assert DatabaseManager(tmp_path / "a.db") is db_a
    finally:
        db_a.close()
        db_b.close()


def test_old_database_migrates_result_json_column(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE signal_snapshots (
            version INTEGER PRIMARY KEY,
            generated_at TEXT NOT NULL,
            trigger TEXT,
            signals_json TEXT NOT NULL,
            realtime_json TEXT
        );
        INSERT INTO metadata (key, value, updated_at) VALUES ('db_version', '3', 'x');
        INSERT INTO signal_snapshots (version, generated_at, trigger, signals_json)
            VALUES (1, '2026-01-01T00:00:00Z', 'manual', '{}');
        """
    )
    conn.commit()
    conn.close()

    db = DatabaseManager(path)
    try:
        columns = [
            row["name"]
            for row in db.conn.execute("PRAGMA table_info(signal_snapshots)").fetchall()
        ]
        assert "result_json" in columns
        row = db.conn.execute(
            "SELECT version, signals_json, result_json FROM signal_snapshots WHERE version = 1"
        ).fetchone()
        assert row["version"] == 1
        assert row["signals_json"] == "{}"
        assert row["result_json"] is None
        version = db.conn.execute(
            "SELECT value FROM metadata WHERE key = 'db_version'"
        ).fetchone()["value"]
        assert int(version) == SCHEMA_VERSION

        # 重复执行初始化/迁移保持幂等
        db._ensure_tables()
        columns_again = [
            row["name"]
            for row in db.conn.execute("PRAGMA table_info(signal_snapshots)").fetchall()
        ]
        assert columns_again.count("result_json") == 1
    finally:
        db.close()


def test_missing_parent_directory_created(tmp_path):
    nested = tmp_path / "nested" / "dir" / "db.sqlite"
    db = DatabaseManager(nested)
    try:
        assert nested.exists()
    finally:
        db.close()
