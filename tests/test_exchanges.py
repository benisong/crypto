import asyncio

import pipeline.collectors as collectors
import storage
from pipeline.exchanges import exchange_candidates, resolve_symbol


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
