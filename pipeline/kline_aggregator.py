"""
L2 聚合引擎：30m → 1H → 4H 实时聚合 + 趋势分析
"""
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
import pandas as pd
import logging

from database import DatabaseManager

logger = logging.getLogger(__name__)


class KlineAggregator:
    def __init__(self, db: DatabaseManager):
        self.db = db

    def aggregate_30m_to_1h(
        self, symbol: str, start_time: int, end_time: int
    ) -> List[Dict]:
        """
        30m → 1H 聚合（SQL 窗口函数）
        每 2 根 30m K线聚合为 1 根 1H K线
        """
        query = """
        WITH aligned_30m AS (
            SELECT
                symbol,
                (open_time / 3600000) * 3600000 as hour_time,
                open_time,
                open, high, low, close, volume
            FROM klines_30m
            WHERE symbol = ?
              AND open_time >= ?
              AND open_time <= ?
              AND open_time + 1800000 <= ?
            ORDER BY open_time ASC
        ),
        hourly_agg AS (
            SELECT
                symbol,
                hour_time,
                open_time,
                open,
                high,
                low,
                close,
                volume,
                ROW_NUMBER() OVER (PARTITION BY symbol, hour_time ORDER BY open_time ASC) as rn,
                COUNT(*) OVER (PARTITION BY symbol, hour_time) as cnt
            FROM aligned_30m
        )
        SELECT
            symbol,
            hour_time as open_time,
            MIN(CASE WHEN rn = 1 THEN open END) as open,
            MAX(high) as high,
            MIN(low) as low,
            MAX(CASE WHEN rn = cnt THEN close END) as close,
            SUM(volume) as volume
        FROM hourly_agg
        GROUP BY symbol, hour_time
        HAVING COUNT(*) = 2
        ORDER BY hour_time ASC
        """

        cursor = self.db.conn.cursor()
        cursor.execute(query, (symbol, start_time, end_time, end_time))
        return [dict(row) for row in cursor.fetchall()]

    def aggregate_to_4h(self, klines_1h: List[Dict], now_ms: Optional[int] = None) -> List[Dict]:
        """
        1H → 4H 聚合（Python pandas）
        每 4 根 1H K线聚合为 1 根 4H K线
        """
        if not klines_1h:
            return []

        df = pd.DataFrame(klines_1h)
        df["timestamp"] = pd.to_datetime(df["open_time"], unit="ms")
        df = df.set_index("timestamp")
        df["bars"] = 1

        # 重采样为 4H（只保留 4 根 1H 齐全的完整桶）
        agg_dict = {
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
            "volume": "sum",
            "bars": "sum",
        }
        df_4h = df.resample("4h", label="left", closed="left").agg(agg_dict)
        df_4h = df_4h[df_4h["bars"] == 4].drop(columns=["bars"])
        df_4h = df_4h.dropna()
        if now_ms is None:
            now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        cutoff = pd.to_datetime(now_ms, unit="ms")
        df_4h = df_4h[df_4h.index + pd.Timedelta(hours=4) <= cutoff]

        result = df_4h.reset_index().to_dict("records")
        # 转换 timestamp 回 ms
        for r in result:
            r["open_time"] = int(r["timestamp"].timestamp() * 1000)
            del r["timestamp"]

        return result

    def get_multi_period_ohlcv(
        self, symbol: str, period: str, bars: int = 120
    ) -> List[List]:
        """
        统一多周期查询接口
        period: '1h', '4h', '1d', '7d', '30d'
        返回格式：[[timestamp, open, high, low, close, volume], ...]
        """
        now = datetime.now(timezone.utc)

        if period == "1h":
            # 查询最近 bars * 2 小时的 30m 数据，然后聚合为 1H
            start_time = int((now - timedelta(hours=bars * 2)).timestamp() * 1000)
            end_time = int(now.timestamp() * 1000)
            klines_1h = self.aggregate_30m_to_1h(symbol, start_time, end_time)
            return [
                [
                    k["open_time"],
                    k["open"],
                    k["high"],
                    k["low"],
                    k["close"],
                    k["volume"],
                ]
                for k in klines_1h[-bars:]
            ]

        elif period == "4h":
            # 先获取 1H，再聚合为 4H
            start_time = int((now - timedelta(hours=bars * 8)).timestamp() * 1000)
            end_time = int(now.timestamp() * 1000)
            klines_1h = self.aggregate_30m_to_1h(symbol, start_time, end_time)
            klines_4h = self.aggregate_to_4h(klines_1h)
            return [
                [
                    k["open_time"],
                    k["open"],
                    k["high"],
                    k["low"],
                    k["close"],
                    k["volume"],
                ]
                for k in klines_4h[-bars:]
            ]

        elif period == "1d":
            # 直接查询 1D 表
            start_time = int((now - timedelta(days=bars + 10)).timestamp() * 1000)
            end_time = int(now.timestamp() * 1000)
            klines_1d = self.db.get_klines_1d(symbol, start_time, end_time, limit=bars)
            return [
                [
                    k["open_time"],
                    k["open"],
                    k["high"],
                    k["low"],
                    k["close"],
                    k["volume"],
                ]
                for k in reversed(klines_1d)
            ]

        elif period == "7d":
            # 1D 数据重采样为 7D
            klines_1d = self.db.get_klines_1d(
                symbol,
                int((now - timedelta(days=bars * 10)).timestamp() * 1000),
                int(now.timestamp() * 1000),
                limit=bars * 10,
            )
            if not klines_1d:
                return []

            df = pd.DataFrame(klines_1d)
            df["timestamp"] = pd.to_datetime(df["open_time"], unit="ms")
            df = df.set_index("timestamp")
            df_7d = (
                df.resample("7D")
                .agg(
                    {
                        "open": "first",
                        "high": "max",
                        "low": "min",
                        "close": "last",
                        "volume": "sum",
                    }
                )
                .dropna()
            )
            result = df_7d.reset_index().to_dict("records")
            return [
                [
                    int(r["timestamp"].timestamp() * 1000),
                    r["open"],
                    r["high"],
                    r["low"],
                    r["close"],
                    r["volume"],
                ]
                for r in result[-bars:]
            ]

        elif period == "30d":
            # 1D 数据重采样为 30D
            klines_1d = self.db.get_klines_1d(
                symbol,
                int((now - timedelta(days=bars * 40)).timestamp() * 1000),
                int(now.timestamp() * 1000),
                limit=bars * 40,
            )
            if not klines_1d:
                return []

            df = pd.DataFrame(klines_1d)
            df["timestamp"] = pd.to_datetime(df["open_time"], unit="ms")
            df = df.set_index("timestamp")
            df_30d = (
                df.resample("30D")
                .agg(
                    {
                        "open": "first",
                        "high": "max",
                        "low": "min",
                        "close": "last",
                        "volume": "sum",
                    }
                )
                .dropna()
            )
            result = df_30d.reset_index().to_dict("records")
            return [
                [
                    int(r["timestamp"].timestamp() * 1000),
                    r["open"],
                    r["high"],
                    r["low"],
                    r["close"],
                    r["volume"],
                ]
                for r in result[-bars:]
            ]

        else:
            raise ValueError(f"Unsupported period: {period}")

    def get_fallback_ohlcv_from_30m(
        self, symbol: str, period: str, bars: int = 120
    ) -> List[List]:
        """1D 数据为空时的兜底：用最近约 30 天 30m 数据临时聚合日线并重采样。"""
        if period not in ("1d", "7d", "30d"):
            return []
        now = datetime.now(timezone.utc)
        end_time = int(now.timestamp() * 1000)
        start_time = int((now - timedelta(days=30)).timestamp() * 1000)
        rows = self.db.get_klines_30m(symbol, start_time, end_time)
        if not rows:
            return []

        grouped = {}
        for row in reversed(rows):
            ts = int(row["open_time"])
            day = (ts // 86400000) * 86400000
            item = grouped.get(day)
            if item is None:
                grouped[day] = {
                    "open_time": day,
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]),
                    "count": 1,
                }
            else:
                item["high"] = max(item["high"], float(row["high"]))
                item["low"] = min(item["low"], float(row["low"]))
                item["close"] = float(row["close"])
                item["volume"] += float(row["volume"])
                item["count"] += 1

        daily = []
        for day in sorted(grouped):
            item = grouped[day]
            if item["count"] < 48:
                continue
            daily.append(
                [
                    item["open_time"],
                    item["open"],
                    item["high"],
                    item["low"],
                    item["close"],
                    item["volume"],
                ]
            )
        if period == "1d":
            return daily[-bars:]

        if not daily:
            return []
        df = pd.DataFrame(
            daily,
            columns=["open_time", "open", "high", "low", "close", "volume"],
        )
        df["timestamp"] = pd.to_datetime(df["open_time"], unit="ms")
        df = df.set_index("timestamp")
        freq = "7D" if period == "7d" else "30D"
        df_resampled = (
            df.resample(freq)
            .agg(
                {
                    "open": "first",
                    "high": "max",
                    "low": "min",
                    "close": "last",
                    "volume": "sum",
                }
            )
            .dropna()
        )
        result = df_resampled.reset_index().to_dict("records")
        return [
            [
                int(r["timestamp"].timestamp() * 1000),
                r["open"],
                r["high"],
                r["low"],
                r["close"],
                r["volume"],
            ]
            for r in result[-bars:]
        ]

    def calculate_trend_indicators(self, ohlcv: List[List]) -> Dict:
        """
        趋势分析：MA5/10/20，支撑阻力位
        """
        if not ohlcv:
            return {}

        df = pd.DataFrame(
            ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"]
        )

        # 移动平均线
        df["ma5"] = df["close"].rolling(5).mean()
        df["ma10"] = df["close"].rolling(10).mean()
        df["ma20"] = df["close"].rolling(20).mean()

        # 支撑阻力（最近 20 根的高低点）
        recent_20 = df.tail(20)
        support = recent_20["low"].min()
        resistance = recent_20["high"].max()

        latest = df.iloc[-1]

        return {
            "ma5": float(latest["ma5"]) if not pd.isna(latest["ma5"]) else None,
            "ma10": float(latest["ma10"]) if not pd.isna(latest["ma10"]) else None,
            "ma20": float(latest["ma20"]) if not pd.isna(latest["ma20"]) else None,
            "support": float(support),
            "resistance": float(resistance),
            "current_price": float(latest["close"]),
        }
