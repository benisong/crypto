"""AI provider adapter wrapping the legacy OpenAI-compatible client logic."""
from typing import Any, Dict


class LegacyAIProvider:
    async def analyze_symbol(
        self,
        symbol: str,
        period: str,
        intelligence: Dict[str, Any],
        fear_greed: Dict[str, Any],
        signal: Dict[str, Any],
    ) -> Dict[str, Any]:
        from pipeline.ai_analyst import generate_briefing

        analysis = await generate_briefing(intelligence, fear_greed, {symbol: signal})
        coins = analysis.get("coins") or {}
        analysis["coins"] = {symbol: coins[symbol]} if symbol in coins else {}
        analysis["from_cache"] = False
        return analysis
