"""按需 AI 分析：提示词构建、程序建议复核、两个新 API 端点（不联网）。"""
import asyncio
import json
import re

import pytest
from fastapi.testclient import TestClient

import pipeline.ai_analyst as ai_analyst
import storage
from app.bootstrap import create_app
from pipeline.runner import LATEST_SIGNAL_FILE


def _sig(symbol, mode):
    if mode == "4h":
        return {
            "symbol": symbol, "strategy_mode": "4h",
            "direction_4h": {"direction": "bullish", "adx": 30.0, "trend_strength": "强",
                             "ema21": 100.0, "ema55": 99.0, "ema144": 98.0, "atr_4h": 2.0},
            "timing_1h": {"rsi": 55.0, "macd_hist": 0.1, "bb_pct_b": 0.5, "bb_position": "middle", "close": 101.0},
            "risk_levels": {"stop_loss": 95.0, "take_profit_1": 110.0, "take_profit_2": 115.0},
            "realtime": {"price": 101.0, "source": "ticker", "ts": "2026-01-01T00:00:00Z",
                         "kline_range": "00:00-00:30", "position": {"vs_ema21_pct": 1.0}},
            "derivatives": {"available": True, "funding_rate_pct": 0.01, "crowding_label": "neutral"},
            "wait_for_pullback": False, "trend_conflict": False, "consolidation_breakout": False, "warnings": [],
        }
    return {
        "symbol": symbol, "strategy_mode": "1h",
        "direction": {"direction": "bullish", "adx": 26.0, "trend_strength": "中",
                      "ema9": 101.0, "ema21": 100.0, "ema55": 98.0, "atr": 1.2},
        "timing_1h": {"rsi": 58.0, "macd_hist": 0.08, "bb_pct_b": 0.55, "bb_position": "middle", "close": 101.0},
        "risk_levels": {"stop_loss": 96.0, "take_profit_1": 108.0, "take_profit_2": 112.0},
        "realtime": {"price": 101.0, "source": "ticker", "ts": "2026-01-01T00:00:00Z",
                     "kline_range": "00:00-00:30", "position": {"vs_ema21_pct": 1.0}},
        "derivatives": {"available": True, "funding_rate_pct": 0.01, "crowding_label": "neutral"},
        "wait_for_pullback": False, "trend_conflict": False, "consolidation_breakout": False, "warnings": [],
    }


def _doc():
    return {
        "version": 7,
        "generated_at": "2026-01-01T00:00:00Z",
        "strategies": {
            "4h": {"signals": {"ETH/USDT": _sig("ETH/USDT", "4h"), "BTC/USDT": _sig("BTC/USDT", "4h")},
                   "ai_analyses": {}, "ai_status": {}},
            "1h": {"signals": {"ETH/USDT": _sig("ETH/USDT", "1h"), "BTC/USDT": _sig("BTC/USDT", "1h")},
                   "ai_analyses": {}, "ai_status": {}},
        },
        "intelligence": {"fed_macro": [{"tag": "[美联储]", "title": "FOMC 维持利率"}],
                         "wall_street": [], "crypto_giants": [], "custom": []},
        "fear_greed": {"today": {"value": 55, "classification": "Greed"}, "yesterday": None},
    }


def _plan(symbol="ETH/USDT"):
    return {
        "decision": "trade",
        "best": {
            "symbol": symbol, "direction": "bullish", "entry_type": "now",
            "entry_price": 101.0, "live_price": 101.0, "stop_loss": 95.0,
            "take_profit_1": 110.0, "take_profit_2": 115.0, "margin": 100.0,
            "qty": 1.0, "notional": 101.0, "rr": 1.5, "max_loss": 6.0,
            "loss_pct_of_balance": 0.6, "sl_dist_pct": 5.9, "adx": 30.0, "notes": [],
        },
        "warnings": [],
        "skips": [],
    }


def _auth(client):
    import pyotp

    r = client.get("/manage-panel")
    secret = re.search(r'id="secret">([A-Z2-7]+)<', r.text).group(1)
    r = client.post("/api/auth/setup", json={"code": pyotp.TOTP(secret).now()})
    assert r.status_code == 200, r.text


@pytest.fixture
def v4_app():
    return create_app(include_news=True, mode="v4")


def test_prompt_contains_computed_data_and_both_timeframes():
    prompt = ai_analyst.build_plan_review_user_prompt(
        "4h", _plan(), {"4h": _sig("ETH/USDT", "4h"), "1h": _sig("ETH/USDT", "1h")},
        {"4h": _sig("BTC/USDT", "4h"), "1h": _sig("BTC/USDT", "1h")},
        _doc()["intelligence"], _doc()["fear_greed"],
    )
    assert "【程序下单建议（程序已计算）】" in prompt
    assert "ETH/USDT" in prompt and "盈亏比: 1.50" in prompt
    assert "【4H 信号】" in prompt and "【1H 信号】" in prompt
    assert "【BTC/USDT 参照信号" in prompt
    assert "美联储·宏观" in prompt and "FOMC 维持利率" in prompt
    assert "禁止自行计算或推算" in prompt
    assert '"time"' not in prompt and "open_time" not in prompt


def test_prompt_for_btc_skips_btc_reference():
    prompt = ai_analyst.build_plan_review_user_prompt(
        "1h", _plan("BTC/USDT"), {"4h": _sig("BTC/USDT", "4h"), "1h": _sig("BTC/USDT", "1h")},
        None, _doc()["intelligence"], _doc()["fear_greed"],
    )
    assert "建议币种即 BTC/USDT，无需额外参照" in prompt
    assert "【BTC/USDT 参照信号" not in prompt


def test_generate_plan_review_parses_json(monkeypatch):
    async def fake_llm(messages):
        assert "程序计算后的结果" in messages[0]["content"]
        return json.dumps({"verdict": "support", "checks": [{"key": "trend", "status": "pass", "detail": "一致"}],
                           "risks": [], "execution_condition": "现价入场", "invalidation": "跌破 95",
                           "text": "复核通过"})

    monkeypatch.setattr(ai_analyst, "call_llm", fake_llm)
    monkeypatch.setattr(ai_analyst, "get_config_value", lambda k, d=None: True if k == "enable_ai" else d)
    out = asyncio.run(ai_analyst.generate_plan_review(
        "4h", _plan(), {"4h": _sig("ETH/USDT", "4h"), "1h": _sig("ETH/USDT", "1h")}, None,
        _doc()["intelligence"], _doc()["fear_greed"],
    ))
    assert out["verdict"] == "support" and out["text"] == "复核通过"


def test_symbol_analyze_endpoint(v4_app):
    LATEST_SIGNAL_FILE.write_text(json.dumps(_doc(), ensure_ascii=False), encoding="utf-8")
    container = v4_app.state.container
    calls = []

    class FakeProvider:
        async def analyze_symbol(self, symbol, period, intelligence, fear_greed, signal):
            calls.append((symbol, period))
            return {"coins": {symbol: f"{symbol} {period} 分析结果"}, "macro_and_fed": "宏观"}

    container.ai_provider = FakeProvider()
    with TestClient(v4_app, base_url="https://testserver") as client:
        assert client.post("/api/ai/analyze/symbol", json={"symbol": "ETH/USDT", "mode": "1h"}).status_code == 401
        _auth(client)
        r = client.post("/api/ai/analyze/symbol", json={"symbol": "ETH/USDT", "mode": "1h"})
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["text"] == "ETH/USDT 1h 分析结果" and j["mode"] == "1h"
        assert calls == [("ETH/USDT", "1h")]
        bad = client.post("/api/ai/analyze/symbol", json={"symbol": "ETH/USDT", "mode": "2h"})
        assert bad.status_code == 400
        missing = client.post("/api/ai/analyze/symbol", json={"symbol": "DOGE/USDT", "mode": "4h"})
        assert missing.status_code == 404


def test_plan_review_endpoint_packs_both_timeframes_and_btc(v4_app, monkeypatch):
    LATEST_SIGNAL_FILE.write_text(json.dumps(_doc(), ensure_ascii=False), encoding="utf-8")
    import app.interfaces.http.routers.ai as ai_router
    captured = {}

    async def fake_review(mode, plan, target_signals, btc_signals, intelligence, fear_greed):
        captured.update(mode=mode, plan=plan, target=target_signals, btc=btc_signals)
        return {"verdict": "caution", "checks": [], "risks": ["x"], "text": "谨慎"}

    monkeypatch.setattr(ai_router, "generate_plan_review", fake_review)
    with TestClient(v4_app, base_url="https://testserver") as client:
        _auth(client)
        r = client.post("/api/plans/ai-review", json={
            "mode": "4h", "plan": _plan("ETH/USDT"),
            "signal": _sig("ETH/USDT", "4h"), "btc_signal": _sig("BTC/USDT", "4h"),
        })
        assert r.status_code == 200, r.text
        assert r.json()["review"]["verdict"] == "caution"
        assert set(captured["target"]) == {"4h", "1h"}
        assert captured["target"]["4h"]["symbol"] == "ETH/USDT"
        assert captured["target"]["1h"]["symbol"] == "ETH/USDT"
        assert set(captured["btc"]) == {"4h", "1h"}
        assert captured["btc"]["4h"]["symbol"] == "BTC/USDT"

        no_best = client.post("/api/plans/ai-review", json={"mode": "4h", "plan": {"best": None}, "signal": None})
        assert no_best.status_code == 400

        r_btc = client.post("/api/plans/ai-review", json={"mode": "1h", "plan": _plan("BTC/USDT")})
        assert r_btc.status_code == 200
        assert captured["btc"] is None
