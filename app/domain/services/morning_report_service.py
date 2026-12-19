"""Morning report service: reuses latest pipeline result and completed AI analyses only."""
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


class MorningReportService:
    def __init__(self, db, clock, latest_file):
        self.db = db
        self.clock = clock
        self.latest_file = latest_file

    def generate(self, date: Optional[str] = None) -> Optional[Dict[str, Any]]:
        report_date = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        existing = self.db.get_morning_report(report_date)
        if existing:
            return existing
        if not self.latest_file.exists():
            return None
        try:
            doc = json.loads(self.latest_file.read_text(encoding="utf-8"))
        except Exception:
            return None

        strategies = doc.get("strategies") or {}
        ai_status = {}
        ai_incomplete = False
        for mode in ("4h", "1h"):
            block = strategies.get(mode) or {}
            statuses = block.get("ai_status") or {}
            analyses = block.get("ai_analyses") or {}
            ai_status[mode] = statuses
            for symbol in (block.get("signals") or {}):
                if symbol not in analyses or statuses.get(symbol) in ("pending", "running", "error"):
                    if "error" not in ((block.get("signals") or {}).get(symbol) or {}):
                        ai_incomplete = True

        first_analysis = {}
        for mode in ("4h", "1h"):
            for analysis in ((strategies.get(mode) or {}).get("ai_analyses") or {}).values():
                if isinstance(analysis, dict) and not analysis.get("error"):
                    first_analysis = analysis
                    break
            if first_analysis:
                break

        ranked = []
        for mode in ("4h", "1h"):
            for symbol, sig in ((strategies.get(mode) or {}).get("signals") or {}).items():
                if not isinstance(sig, dict) or "error" in sig:
                    continue
                direction_obj = sig.get("direction_4h") or sig.get("direction") or {}
                adx_val = direction_obj.get("adx") or 0
                dir_val = direction_obj.get("direction", "neutral")
                ranked.append({
                    "symbol": symbol, "mode": mode, "direction": dir_val,
                    "score": round(float(adx_val), 2) if dir_val != "neutral" else 0,
                })
        ranked.sort(key=lambda x: x["score"], reverse=True)
        ranked = ranked[:5]

        intelligence = doc.get("intelligence") or {}
        focus = []
        for channel in ("fed_macro", "wall_street", "crypto_giants"):
            items = intelligence.get(channel) or []
            if items:
                focus.append(f"{items[0].get('tag', '')} {items[0].get('title', '')}")

        report = {
            "report_date": report_date,
            "generated_at": self.clock.now_iso(),
            "source_version": doc.get("version"),
            "market_overview": {
                "enabled": bool(first_analysis),
                "macro_and_fed": first_analysis.get("macro_and_fed", ""),
                "wall_street_flow": first_analysis.get("wall_street_flow", ""),
                "crypto_giants": first_analysis.get("crypto_giants", ""),
                "market_sentiment_label": first_analysis.get("market_sentiment_label", ""),
            },
            "top_signals": ranked,
            "daily_focus": focus,
            "ai_incomplete": ai_incomplete,
            "ai_status": ai_status,
        }
        self.db.set_morning_report(report_date, report)
        return report
