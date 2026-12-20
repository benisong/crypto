import asyncio

import pytest

import pipeline.collectors as collectors
import storage
from pipeline.exchanges import (
    exchange_candidates,
    resolve_derivative_symbol,
    resolve_symbol,
)


def test_exchange_candidates_default_and_fallback():
    storage.set_config_value("market_fallback_exchanges", ["okx", "okx", "bybit"])
    assert exchange_candidates() == ["binance", "okx", "bybit"]


def test_resolve_symbol_binance_and_okx():
    binance_like = type("Ex", (), {"markets": {"BTC/USDT": {"base": "BTC", "quote": "USDT"}}})()
    assert resolve_symbol(binance_like, "BTC/USDT") == "BTC/USDT"

    okx_like = type(
        "Ex",
        (),
        {"markets": {"BTC/USDT:USDT": {"base": "BTC", "quote": "USDT", "swap": True}}},
    )()
    assert resolve_symbol(okx_like, "BTC/USDT") == "BTC/USDT:USDT"

    generic_like = type(
        "Ex",
        (),
        {"markets": {"ETH/USDT:USDT": {"base": "ETH", "quote": "USDT", "contract": True}}},
    )()
    assert resolve_symbol(generic_like, "ETH/USDT") == "ETH/USDT:USDT"


def test_resolve_derivative_symbol_prefers_contract_over_spot():
    binance_like = type(
        "Ex",
        (),
        {
            "markets": {
                "BTC/USDT": {"base": "BTC", "quote": "USDT", "spot": True},
                "BTC/USDT:USDT": {
                    "base": "BTC", "quote": "USDT", "swap": True, "contract": True,
                },
            }
        },
    )()
    assert resolve_derivative_symbol(binance_like, "BTC/USDT") == "BTC/USDT:USDT"


def test_derivative_provider_fetches_contract_symbol(monkeypatch):
    from app.adapters.derivatives import CcxtDerivativeProvider
    import pipeline.exchanges as exchanges

    seen = []

    class FakeExchange:
        markets = {
            "BTC/USDT": {"base": "BTC", "quote": "USDT", "spot": True},
            "BTC/USDT:USDT": {
                "base": "BTC", "quote": "USDT", "swap": True, "contract": True,
            },
        }

        def load_markets(self):
            pass

        def fetch_funding_rate(self, symbol):
            seen.append(("funding", symbol))
            if ":" not in symbol:
                raise RuntimeError("supports linear and inverse contracts only")
            return {"fundingRate": 0.0001}

        def fetch_open_interest(self, symbol):
            seen.append(("oi", symbol))
            return {"openInterestAmount": 123.0, "openInterestValue": 456789.0}

        def fetch_ticker(self, symbol):
            seen.append(("ticker", symbol))
            if ":" in symbol:
                return {"last": 101.0, "percentage": 4.5, "quoteVolume": 3000.0}
            return {"last": 100.0, "percentage": 4.0, "quoteVolume": 1000.0}

        def fetch_open_interest_history(self, symbol, timeframe="1h", limit=25):
            seen.append(("oi_history", symbol))
            return [
                {"openInterestAmount": 100.0},
                {"openInterestAmount": 112.0},
            ]

    monkeypatch.setattr(exchanges, "make_exchange", lambda name, timeout=None: FakeExchange())
    snap = CcxtDerivativeProvider().fetch("BTC/USDT")
    assert snap.available is True
    assert snap.funding_rate_pct == pytest.approx(0.01)
    assert snap.open_interest == 123.0
    assert ("funding", "BTC/USDT:USDT") in seen
    assert ("oi", "BTC/USDT:USDT") in seen
    assert snap.spot_price == 100.0
    assert snap.perp_price == 101.0
    assert snap.basis_pct == pytest.approx(1.0)
    assert snap.spot_change_24h_pct == 4.0
    assert snap.perp_change_24h_pct == 4.5
    assert snap.volume_ratio == pytest.approx(3.0)
    assert snap.open_interest_change_24h_pct == pytest.approx(12.0)
    assert ("ticker", "BTC/USDT") in seen
    assert ("ticker", "BTC/USDT:USDT") in seen
    assert ("oi_history", "BTC/USDT:USDT") in seen


def test_realtime_tickers_per_symbol_fallback_without_retry(monkeypatch):
    storage.set_config_value("market_fallback_exchanges", ["okx"])
    calls = []

    class FakeExchange:
        def __init__(self, name, prices):
            self.name = name
            self.prices = prices
            self.markets = {}
            self.loaded = False

        def load_markets(self):
            self.loaded = True
            if self.name == "okx":
                self.markets = {"ETH/USDT:USDT": {"base": "ETH", "quote": "USDT", "swap": True}}

        def fetch_ticker(self, symbol):
            calls.append((self.name, symbol))
            if symbol in self.prices:
                return {"last": self.prices[symbol], "datetime": "2026-01-01T00:00:00Z"}
            raise RuntimeError(f"{self.name} failed {symbol}")

    exchanges = {
        "binance": FakeExchange("binance", {"BTC/USDT": 100.0}),
        "okx": FakeExchange("okx", {"ETH/USDT:USDT": 200.0}),
    }

    monkeypatch.setattr(collectors, "exchange_candidates", lambda: ["binance", "okx"])
    monkeypatch.setattr(collectors, "make_exchange", lambda name, timeout=None: exchanges[name])

    # 旧实现会在 BTC 成功后提前返回，导致 ETH 不会尝试 OKX
    monkeypatch.setattr(collectors, "make_exchange", lambda name, timeout=None: exchanges[name])
    result = asyncio.run(collectors.fetch_realtime_tickers(["BTC/USDT", "ETH/USDT"]))

    assert result["BTC/USDT"]["success"] is True
    assert result["BTC/USDT"]["exchange"] == "binance"
    assert result["ETH/USDT"]["success"] is True
    assert result["ETH/USDT"]["exchange"] == "okx"
    # 每个候选交易所只请求一次；BTC 成功后不再对 OKX 请求 BTC
    assert calls.count(("binance", "BTC/USDT")) == 1
    assert calls.count(("binance", "ETH/USDT")) == 1
    assert calls.count(("okx", "ETH/USDT:USDT")) == 1
    assert ("okx", "BTC/USDT") not in calls


def test_realtime_tickers_all_failed_records_errors(monkeypatch):
    storage.set_config_value("market_fallback_exchanges", ["okx"])

    class FailingExchange:
        markets = {}

        def load_markets(self):
            pass

        def fetch_ticker(self, symbol):
            raise RuntimeError("boom")

    monkeypatch.setattr(collectors, "exchange_candidates", lambda: ["binance", "okx"])
    monkeypatch.setattr(
        collectors, "make_exchange", lambda name, timeout=None: FailingExchange()
    )
    result = asyncio.run(collectors.fetch_realtime_tickers(["BTC/USDT"]))
    assert result["BTC/USDT"]["success"] is False
    assert "binance" in result["BTC/USDT"]["error"]
    assert "okx" in result["BTC/USDT"]["error"]


def test_rss_feed_sanitizes_links(monkeypatch):
    rss = """<?xml version="1.0"?>
    <rss version="2.0"><channel><title>t</title>
      <item><title>good</title><link>https://example.com/news</link></item>
      <item><title>bad</title><link>javascript:alert(1)</link></item>
      <item><title>data</title><link>data:text/html,hi</link></item>
    </channel></rss>"""

    class FakeResponse:
        text = rss

        def raise_for_status(self):
            pass

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url):
            return FakeResponse()

    monkeypatch.setattr(collectors, "make_async_client", lambda **kwargs: FakeClient())
    items = asyncio.run(collectors.fetch_rss_feed("https://example.com/rss", "[T]"))
    by_title = {item["title"]: item for item in items}
    assert by_title["good"]["link"] == "https://example.com/news"
    assert by_title["bad"]["link"] == ""
    assert by_title["data"]["link"] == ""
