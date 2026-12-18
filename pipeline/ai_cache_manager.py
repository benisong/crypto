"""
AI 分析服务：按需分析（无缓存）+ 早报生成
"""
from datetime import datetime, timezone
from typing import Any, Dict
import logging

from database import DatabaseManager
from pipeline.ai_analyst import generate_briefing

logger = logging.getLogger(__name__)


class AICacheManager:
    def __init__(self, db: DatabaseManager):
        self.db = db

    async def analyze_symbol(
        self,
        symbol: str,
        period: str,
        intelligence: Dict,
        fear_greed: Dict,
        signal: Dict,
    ) -> Dict:
        """每次调用直接请求 AI（不缓存），只保留当前币种点评。"""
        analysis = await generate_briefing(intelligence, fear_greed, {symbol: signal})
        coins = analysis.get("coins") or {}
        analysis["coins"] = {symbol: coins[symbol]} if symbol in coins else {}
        analysis["from_cache"] = False
        return analysis

    async def generate_morning_report(
        self, intelligence: Dict, fear_greed: Dict, all_signals: Dict[str, Dict]
    ) -> Dict:
        """
        生成早报（每日 UTC 00:00）
        """
        report_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        existing = self.db.get_morning_report(report_date)
        if existing:
            logger.info(f"[早报] 已存在: {report_date}")
            return existing

        logger.info(f"[早报] 开始生成: {report_date}")
        briefing = await generate_briefing(intelligence, fear_greed, all_signals)

        report = {
            "report_date": report_date,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "market_overview": briefing,
            "top_signals": self._rank_signals(all_signals),
            "daily_focus": self._extract_daily_focus(intelligence),
        }

        self.db.set_morning_report(report_date, report)
        logger.info(f"[早报] 生成完成: {report_date}")
        return report

    def _rank_signals(self, all_signals: Dict[str, Dict]) -> list:
        """排序信号：按综合得分降序"""
        ranked = []
        for symbol, signal in all_signals.items():
            if "error" not in signal and "direction_4h" in signal:
                direction = signal["direction_4h"].get("direction", "neutral")
                adx = signal["direction_4h"].get("adx", 0)
                score = adx if direction != "neutral" else 0
                ranked.append(
                    {
                        "symbol": symbol,
                        "score": round(score, 2),
                        "direction": direction,
                    }
                )

        ranked.sort(key=lambda x: x["score"], reverse=True)
        return ranked[:5]

    def _extract_daily_focus(self, intelligence: Dict) -> list:
        """提取每日焦点新闻（取各频道头条）"""
        focus = []
        for category in ["fed_macro", "wall_street", "crypto_giants"]:
            if intelligence.get(category) and len(intelligence[category]) > 0:
                top_news = intelligence[category][0]
                focus.append(f"{top_news.get('tag', '')} {top_news.get('title', '')}")
        return focus

    def cleanup_expired_cache(self) -> int:
        """清理过期缓存（由定时任务调用）"""
        result = self.db.cleanup_expired_data()
        return result.get("ai_cache_expired", 0)
