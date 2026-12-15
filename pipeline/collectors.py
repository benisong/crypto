"""
盘面 + 四维全景金融情报采集
"""
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Any
from urllib.parse import quote

import ccxt
import feedparser

from netutil import ccxt_proxies, make_async_client
from storage import get_config_value


# RSS 源配置（已验证可访问的中文源）
# Google News 需使用 ceid=CN:zh-Hans（简体）或 ceid=TW:zh-Hant（繁体），两者均返回中文标题
_GN_CN = "hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
_GN_TW = "hl=zh-TW&gl=TW&ceid=TW:zh-Hant"

RSS_FEEDS = {
    # 频道1：美联储与宏观调控
    "fed_macro": [
        {
            # 华尔街见闻：宏观财经中文头条（已验证可访问）
            "url": "https://wallstreetcn.com/rss",
            "tag": "[宏观]"
        },
        {
            # Google 新闻简体中文：美联储/CPI/利率
            "url": f"https://news.google.com/rss/search?q={quote('美联储 OR FOMC OR 鲍威尔 OR CPI OR 加息 OR 降息')}&{_GN_CN}",
            "tag": "[美联储]"
        },
        {
            # Google 新闻简体中文：宏观经济
            "url": f"https://news.google.com/rss/search?q={quote('美国经济 OR 通胀 OR 非农就业 OR 美联储政策')}&{_GN_CN}",
            "tag": "[宏观]"
        }
    ],
    # 频道2：华尔街与机构动态
    "wall_street": [
        {
            # Google 新闻简体中文：比特币ETF/机构资金
            "url": f"https://news.google.com/rss/search?q={quote('比特币ETF OR 贝莱德 OR 富达 OR 机构买入 OR 华尔街加密')}&{_GN_CN}",
            "tag": "[ETF]"
        },
        {
            # Google 新闻繁体中文（台湾）：加密机构动态，补充简体覆盖不到的内容
            "url": f"https://news.google.com/rss/search?q={quote('比特幣 ETF OR 機構 OR 華爾街 加密貨幣')}&{_GN_TW}",
            "tag": "[机构]"
        }
    ],
    # 频道3：加密巨头与监管动向
    "crypto_giants": [
        {
            # Google 新闻简体中文：加密监管/巨头
            "url": f"https://news.google.com/rss/search?q={quote('MicroStrategy OR Tether OR 币安 OR 加密监管 OR SEC比特币')}&{_GN_CN}",
            "tag": "[监管]"
        },
        {
            # Google 新闻繁体中文：加密巨头动向
            "url": f"https://news.google.com/rss/search?q={quote('比特幣 OR 以太坊 OR 加密貨幣 監管 OR MicroStrategy')}&{_GN_TW}",
            "tag": "[快讯]"
        }
    ]
}


def _exchange_candidates() -> List[str]:
    """主力取 Binance 永续，备用源仅在配置中显式开启时使用"""
    candidates = ["binance"]
    for name in get_config_value("market_fallback_exchanges", []) or []:
        if name and name not in candidates:
            candidates.append(name)
    return candidates


def _resolve_symbol(exchange, symbol: str) -> str:
    """
    把 "BTC/USDT" 解析为该交易所实际可用的合约 symbol。
    Binance 永续直接用 "BTC/USDT"；OKX 等需要 "BTC/USDT:USDT"。
    """
    markets = exchange.markets or {}
    if symbol in markets:
        return symbol

    swap = f"{symbol}:USDT"
    if swap in markets:
        return swap

    # 兜底：按 base/quote 找任意 swap 市场
    base, _, quote = symbol.partition("/")
    for market in markets.values():
        if (market.get("base") == base and market.get("quote") == quote
                and (market.get("swap") or market.get("contract"))):
            return market["symbol"]

    return symbol


def _collect_sync(exchange, symbol: str) -> Dict[str, Any]:
    """单个交易所的同步采集逻辑"""
    exchange.load_markets()
    resolved = _resolve_symbol(exchange, symbol)

    # 仅取已收盘的蜡烛：丢弃最后一根未完结 K 线，杜绝未来函数
    ohlcv_4h = exchange.fetch_ohlcv(resolved, "4h", limit=121)[:-1]
    ohlcv_1h = exchange.fetch_ohlcv(resolved, "1h", limit=121)[:-1]

    if len(ohlcv_4h) < 60 or len(ohlcv_1h) < 60:
        raise ValueError(f"{resolved} K 线数量不足（4H={len(ohlcv_4h)}, 1H={len(ohlcv_1h)}）")

    # 资金费率
    funding_rate = 0.0
    try:
        funding_info = exchange.fetch_funding_rate(resolved)
        funding_rate = funding_info.get("fundingRate", 0.0) or 0.0
    except Exception:
        pass

    # 24h 行情
    ticker = exchange.fetch_ticker(resolved)

    # 持仓量
    open_interest = 0.0
    try:
        oi_data = exchange.fetch_open_interest(resolved)
        open_interest = oi_data.get("openInterest", 0.0) or 0.0
    except Exception:
        pass

    return {
        "symbol": symbol,
        "success": True,
        "exchange": exchange.id,
        "exchange_symbol": resolved,
        "ohlcv_4h": ohlcv_4h,
        "ohlcv_1h": ohlcv_1h,
        "funding_rate": funding_rate,
        "open_interest": open_interest,
        "volume_24h": ticker.get("quoteVolume", 0.0) or 0.0,
        "last_price": ticker.get("last", 0.0) or 0.0,
    }


async def collect_market_data(symbol: str) -> Dict[str, Any]:
    """
    采集单个币种的盘面数据（单币种异常隔离）
    - 4H K线（120根）、1H K线（120根）
    - 实时资金费率、合约持仓量、24h 成交额
    """
    errors = []

    for name in _exchange_candidates():
        exchange_config = {
            "enableRateLimit": True,
            "options": {"defaultType": "future"},
        }
        proxies = ccxt_proxies()
        if proxies:
            exchange_config["proxies"] = proxies

        try:
            exchange = getattr(ccxt, name)(exchange_config)
            return await asyncio.to_thread(_collect_sync, exchange, symbol)
        except Exception as e:
            errors.append(f"{name}: {str(e).splitlines()[0][:160]}")

    return {
        "symbol": symbol,
        "success": False,
        "error": " | ".join(errors),
    }


async def fetch_realtime_tickers(symbols: List[str]) -> Dict[str, Dict[str, Any]]:
    """
    拉取 ticker 实时价，仅作 1H/短期策略参照，不写入 K 线库、不参与 4H 计算。
    每个币种独立成败；所有候选交易所都失败时返回 success=False。
    """

    def _fetch_sync() -> Dict[str, Dict[str, Any]]:
        result: Dict[str, Dict[str, Any]] = {}
        last_err = ""
        for name in _exchange_candidates():
            exchange_config = {
                "enableRateLimit": True,
                "timeout": 5000,
                "options": {"defaultType": "future"},
            }
            proxies = ccxt_proxies()
            if proxies:
                exchange_config["proxies"] = proxies
            try:
                exchange = getattr(ccxt, name)(exchange_config)
                exchange.load_markets()
            except Exception as e:
                last_err = f"{name}: {str(e).splitlines()[0][:160]}"
                continue

            for symbol in symbols:
                try:
                    resolved = _resolve_symbol(exchange, symbol)
                    ticker = exchange.fetch_ticker(resolved)
                    price = ticker.get("last")
                    if price is None:
                        raise ValueError("ticker 无 last 价格")
                    result[symbol] = {
                        "success": True,
                        "price": float(price),
                        "ts": ticker.get("datetime")
                        or datetime.now(timezone.utc).isoformat(),
                        "exchange": name,
                    }
                except Exception as e:
                    result.setdefault(symbol, {
                        "success": False,
                        "error": f"{name}: {str(e).splitlines()[0][:160]}",
                    })

            if any(item.get("success") for item in result.values()):
                return result

        for symbol in symbols:
            result.setdefault(
                symbol, {"success": False, "error": last_err or "无可用交易所"}
            )
        return result

    return await asyncio.to_thread(_fetch_sync)


async def fetch_rss_feed(url: str, tag: str, timeout: int = 10) -> List[Dict[str, str]]:
    """获取单个 RSS 源"""
    try:
        async with make_async_client(timeout=timeout) as client:
            response = await client.get(url)
            response.raise_for_status()

            feed = feedparser.parse(response.text)

            # 过滤最近 4 小时的快讯
            cutoff_time = datetime.utcnow() - timedelta(hours=4)
            items = []

            for entry in feed.entries[:20]:  # 只取最新 20 条
                published = None
                if hasattr(entry, "published_parsed") and entry.published_parsed:
                    published = datetime(*entry.published_parsed[:6])
                elif hasattr(entry, "updated_parsed") and entry.updated_parsed:
                    published = datetime(*entry.updated_parsed[:6])

                # 如果无法解析时间，则保留
                if published and published < cutoff_time:
                    continue

                items.append({
                    "title": entry.get("title", ""),
                    "link": entry.get("link", ""),
                    "published": published.isoformat() if published else "",
                    "tag": tag
                })

            return items

    except Exception as e:
        print(f"Failed to fetch RSS {url}: {e}")
        return []


async def collect_intelligence() -> Dict[str, List[Dict[str, str]]]:
    """
    并发采集四维全景金融情报
    """
    all_feeds = []

    # 展开所有 RSS 源
    for category, feeds in RSS_FEEDS.items():
        for feed in feeds:
            all_feeds.append((category, feed["url"], feed["tag"]))

    # 添加自定义 RSS
    custom_feeds = get_config_value("custom_rss_feeds", [])
    for feed in custom_feeds:
        all_feeds.append(("custom", feed.get("url", ""), feed.get("tag", "[CUSTOM]")))

    # 并发获取所有 RSS
    tasks = [fetch_rss_feed(url, tag) for _, url, tag in all_feeds]
    results = await asyncio.gather(*tasks)

    # 分类整理
    intelligence = {
        "fed_macro": [],
        "wall_street": [],
        "crypto_giants": [],
        "custom": []
    }

    for (category, _, _), items in zip(all_feeds, results):
        intelligence[category].extend(items)

    # 去重（基于标题）
    for category in intelligence:
        seen_titles = set()
        unique_items = []
        for item in intelligence[category]:
            if item["title"] not in seen_titles:
                seen_titles.add(item["title"])
                unique_items.append(item)
        intelligence[category] = unique_items

    return intelligence


async def fetch_fear_greed_index() -> Dict[str, Any]:
    """获取恐慌贪婪指数"""
    try:
        url = "https://api.alternative.me/fng/?limit=2"

        async with make_async_client(timeout=10) as client:
            response = await client.get(url)
            response.raise_for_status()
            data = response.json()

            if data.get("data"):
                return {
                    "today": {
                        "value": int(data["data"][0]["value"]),
                        "classification": data["data"][0]["value_classification"],
                        "timestamp": data["data"][0]["timestamp"]
                    },
                    "yesterday": {
                        "value": int(data["data"][1]["value"]) if len(data["data"]) > 1 else None,
                        "classification": data["data"][1]["value_classification"] if len(data["data"]) > 1 else None
                    }
                }

    except Exception as e:
        print(f"Failed to fetch Fear & Greed Index: {e}")

    return {"today": None, "yesterday": None}


async def run_collection() -> Dict[str, Any]:
    """
    运行完整采集流程
    """
    symbols = get_config_value("symbols", ["BTC/USDT", "ETH/USDT", "SOL/USDT"])

    # 并发采集盘面数据
    market_tasks = [collect_market_data(symbol) for symbol in symbols]
    market_data = await asyncio.gather(*market_tasks)

    # 并发采集情报和指数
    intelligence, fear_greed = await asyncio.gather(
        collect_intelligence(),
        fetch_fear_greed_index()
    )

    return {
        "market_data": {item["symbol"]: item for item in market_data},
        "intelligence": intelligence,
        "fear_greed_index": fear_greed,
        "collected_at": datetime.utcnow().isoformat()
    }
