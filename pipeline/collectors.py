"""
盘面 + 四维全景金融情报采集
"""
import asyncio
import random
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Any
from urllib.parse import quote

import feedparser

from netutil import make_async_client
from pipeline.exchanges import exchange_candidates, make_exchange, resolve_symbol
from storage import get_config_value


# RSS 源配置（已验证可访问的中文源）
# Google News 需使用 ceid=CN:zh-Hans（简体）或 ceid=TW:zh-Hant（繁体），两者均返回中文标题
_GN_CN = "hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
_GN_TW = "hl=zh-TW&gl=TW&ceid=TW:zh-Hant"

RSS_FEEDS = {
    # 频道1：美联储与宏观调控
    "fed_macro": [
        {
            # FT中文网：财经/宏观中文新闻（更新频率较低，放宽到 48 小时）
            "url": "https://www.ftchinese.com/rss/feed",
            "tag": "[宏观]",
            "max_age_hours": 48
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
            # PANews：中文加密行业新闻（已验证 RSS 可用）
            "url": "https://www.panewslab.com/rss.xml",
            "tag": "[机构]"
        }
    ],
    # 频道3：加密巨头与监管动向
    "crypto_giants": [
        {
            # Cointelegraph 中文：加密行业与监管新闻（原 cn 域名 301 到此；更新较慢，放宽到 24 小时）
            "url": "https://cointelegraph-cn.com/rss",
            "tag": "[快讯]",
            "max_age_hours": 24
        },
        {
            # ChainCatcher：中文加密行业新闻（已验证 RSS 可用）
            "url": "https://www.chaincatcher.com/rss.xml",
            "tag": "[监管]"
        }
    ]
}


async def fetch_realtime_tickers(symbols: List[str]) -> Dict[str, Dict[str, Any]]:
    """
    拉取 ticker 实时价，仅作 1H/短期策略参照，不写入 K 线库、不参与 4H 计算。
    每个币种独立成败；所有候选交易所都失败时返回 success=False。
    """

    def _fetch_sync() -> Dict[str, Dict[str, Any]]:
        result: Dict[str, Dict[str, Any]] = {}
        pending = set(symbols)
        errors: Dict[str, List[str]] = {symbol: [] for symbol in symbols}
        order = list(symbols)

        for name in exchange_candidates():
            if not pending:
                break
            try:
                exchange = make_exchange(name, timeout=5000)
                exchange.load_markets()
            except Exception as e:
                err = f"{name}: {str(e).splitlines()[0][:160]}"
                for symbol in pending:
                    errors[symbol].append(err)
                continue

            for symbol in order:
                if symbol not in pending:
                    continue
                try:
                    resolved = resolve_symbol(exchange, symbol)
                    ticker = exchange.fetch_ticker(resolved)
                    price = ticker.get("last")
                    if price is None or float(price) <= 0:
                        raise ValueError("ticker 无有效 last 价格")
                    result[symbol] = {
                        "success": True,
                        "price": float(price),
                        "ts": ticker.get("datetime")
                        or datetime.now(timezone.utc).isoformat(),
                        "exchange": name,
                    }
                    pending.discard(symbol)
                except Exception as e:
                    errors[symbol].append(f"{name}: {str(e).splitlines()[0][:160]}")

        for symbol in order:
            if symbol not in result:
                result[symbol] = {
                    "success": False,
                    "error": " | ".join(errors[symbol]) or "无可用交易所",
                }
        return result

    return await asyncio.to_thread(_fetch_sync)


async def fetch_rss_feed(url: str, tag: str, timeout: int = 10, max_age_hours: float = 4) -> List[Dict[str, str]]:
    """获取单个 RSS 源"""
    try:
        async with make_async_client(timeout=timeout, follow_redirects=True) as client:
            response = await client.get(url)
            response.raise_for_status()

            feed = feedparser.parse(response.text)

            # 过滤 max_age_hours 内的快讯（低频源可单独放宽）
            cutoff_time = datetime.utcnow() - timedelta(hours=max_age_hours)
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

                raw_link = str(entry.get("link", "") or "").strip()
                link = ""
                if raw_link.lower().startswith(("http://", "https://")):
                    link = raw_link
                items.append({
                    "title": entry.get("title", ""),
                    "link": link,
                    "published": published.isoformat() if published else "",
                    "tag": tag
                })

            return items

    except Exception as e:
        print(f"Failed to fetch RSS {url}: {e}")
        return []


async def collect_intelligence() -> Dict[str, List[Dict[str, str]]]:
    """
    顺序采集四维全景金融情报（每次随机打乱源顺序，不并发，降低被反爬/限流风险）
    """
    all_feeds = []

    # 展开所有 RSS 源
    for category, feeds in RSS_FEEDS.items():
        for feed in feeds:
            all_feeds.append((category, str(feed["url"]), str(feed["tag"]), float(feed.get("max_age_hours", 4))))

    # 添加自定义 RSS
    custom_feeds = get_config_value("custom_rss_feeds", [])
    for feed in custom_feeds:
        all_feeds.append(("custom", str(feed.get("url", "")), str(feed.get("tag", "[CUSTOM]")), float(feed.get("max_age_hours", 4))))

    # 随机顺序、逐个抓取（不并发）
    random.shuffle(all_feeds)
    results = []
    for _, url, tag, age_h in all_feeds:
        results.append(await fetch_rss_feed(url, tag, max_age_hours=age_h))

    # 分类整理
    intelligence = {
        "fed_macro": [],
        "wall_street": [],
        "crypto_giants": [],
        "custom": []
    }

    for (category, _, _, _), items in zip(all_feeds, results):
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
