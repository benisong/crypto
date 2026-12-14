"""
AI 缓存管理器：1 小时 TTL + 早报生成
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
import logging

from database import DatabaseManager
from pipeline.ai_analyst import generate_briefing

logger = logging.getLogger(__name__)


class AICacheManager:
    def __init__(self, db: DatabaseManager):
        self.db = db

    def _generate_cache_key(
        self, symbol: str, period: str, start_time: int, end_time: int
    ) -> str:
        """
        生成缓存键：symbol:period:date_range_hash:hour
        """
        date_range = f"{start_time}_{end_time}"
        date_hash = hashlib.md5(date_range.encode()).hexdigest()[:8]
        current_hour = datetime.now(timezone.utc).strftime("%Y%m%d%H")
        return f"{symbol}:{period}:{date_hash}:{current_hour}"

    async def get_or_generate_ai_analysis(
        self,
        symbol: str,
        period: str,
        intelligence: Dict,
        fear_greed: Dict,
        signal: Dict,
    ) -> Dict:
        """
        获取或生成 AI 分析（带缓存）
        """
        # 生成缓存键：按「自然日 + 当前小时」稳定，同一小时内重复刷新直接命中
        now = datetime.now(timezone.utc)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        start_time = int(day_start.timestamp() * 1000)
        end_time = int((day_start + timedelta(days=1)).timestamp() * 1000 - 1)
        cache_key = self._generate_cache_key(symbol, period, start_time, end_time)

        # 尝试从缓存获取
        cached = self.db.get_ai_cache(cache_key)
        if cached:
            # 历史版本会把失败结果也写入缓存，遇到错误缓存按未命中处理
            if cached.get("error"):
                logger.info(f"[AI 缓存] 忽略历史错误缓存: {cache_key}")
            else:
                logger.info(f"[AI 缓存] 命中: {cache_key}")
                cached["from_cache"] = True
                return cached

        # 缓存未命中，生成新分析
        logger.info(f"[AI 缓存] 未命中，调用 AI: {cache_key}")
        analysis = await generate_briefing(intelligence, fear_greed, {symbol: signal})

        # 上游失败不写缓存，避免这一小时内所有刷新都拿到错误结果
        if analysis.get("error"):
            analysis["from_cache"] = False
            return analysis

        # 每个币种的缓存只保留自己的点评，避免前端合并多币种时互相覆盖
        coins = analysis.get("coins") or {}
        analysis["coins"] = {symbol: coins[symbol]} if symbol in coins else {}

        # 存入缓存
        date_hash = hashlib.md5(f"{start_time}_{end_time}".encode()).hexdigest()[:8]
        self.db.set_ai_cache(cache_key, symbol, period, date_hash, analysis)

        analysis["from_cache"] = False
        return analysis

    async def generate_morning_report(
        self, intelligence: Dict, fear_greed: Dict, all_signals: Dict[str, Dict]
    ) -> Dict:
        """
        生成早报（每日 UTC 00:00）
        """
        report_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        # 检查今日是否已生成
        existing = self.db.get_morning_report(report_date)
        if existing:
            logger.info(f"[早报] 已存在: {report_date}")
            return existing

        # 生成综合早报
        logger.info(f"[早报] 开始生成: {report_date}")
        briefing = await generate_briefing(intelligence, fear_greed, all_signals)

        # 添加早报专属内容
        report = {
            "report_date": report_date,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "market_overview": briefing,
            "top_signals": self._rank_signals(all_signals),
            "daily_focus": self._extract_daily_focus(intelligence),
        }

        # 存入数据库
        self.db.set_morning_report(report_date, report)

        logger.info(f"[早报] 生成完成: {report_date}")
        return report

    def _rank_signals(self, all_signals: Dict[str, Dict]) -> list:
        """
        排序信号：按综合得分降序
        """
        ranked = []
        for symbol, signal in all_signals.items():
            if "error" not in signal and "direction_4h" in signal:
                direction = signal["direction_4h"].get("direction", "neutral")
                adx = signal["direction_4h"].get("adx", 0)

                # 简单评分：趋势明确且强度高的优先
                score = adx if direction != "neutral" else 0

                ranked.append(
                    {
                        "symbol": symbol,
                        "score": round(score, 2),
                        "direction": direction,
                    }
                )

        ranked.sort(key=lambda x: x["score"], reverse=True)
        return ranked[:5]  # 返回 Top 5

    def _extract_daily_focus(self, intelligence: Dict) -> list:
        """
        提取每日焦点新闻（取各频道头条）
        """
        focus = []
        for category in ["fed_macro", "wall_street", "crypto_giants"]:
            if intelligence.get(category) and len(intelligence[category]) > 0:
                top_news = intelligence[category][0]
                focus.append(f"{top_news.get('tag', '')} {top_news.get('title', '')}")
        return focus

    def cleanup_expired_cache(self) -> int:
        """
        清理过期缓存（由定时任务调用）
        """
        result = self.db.cleanup_expired_data()
        return result.get("ai_cache_expired", 0)
