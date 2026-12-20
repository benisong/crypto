"""交易所适配公共层：候选列表、symbol 解析、交易所实例构造。"""
from typing import List, Optional

import ccxt

from netutil import ccxt_proxies
from storage import get_config_value


def exchange_candidates() -> List[str]:
    """主力 Binance 永续，备用源按 market_fallback_exchanges 顺序追加。"""
    candidates = ["binance"]
    for name in get_config_value("market_fallback_exchanges", []) or []:
        clean = str(name).strip().lower()
        if clean and clean not in candidates:
            candidates.append(clean)
    return candidates


def resolve_symbol(exchange, symbol: str) -> str:
    """
    把 "BTC/USDT" 解析为该交易所实际可用的合约 symbol。
    Binance 永续直接用 "BTC/USDT"；OKX 等需要 "BTC/USDT:USDT"。
    """
    markets = getattr(exchange, "markets", None) or {}
    if symbol in markets:
        return symbol

    swap = f"{symbol}:USDT"
    if swap in markets:
        return swap

    base, _, quote = symbol.partition("/")
    for market in markets.values():
        if (
            market.get("base") == base
            and market.get("quote") == quote
            and (market.get("swap") or market.get("contract"))
        ):
            return market["symbol"]

    return symbol


def resolve_derivative_symbol(exchange, symbol: str) -> str:
    """解析为永续/合约 symbol，优先于同名现货（衍生品接口只接受合约）。"""
    markets = getattr(exchange, "markets", None) or {}
    base, _, quote = symbol.partition("/")
    swap = f"{symbol}:USDT"
    if swap in markets:
        return swap
    for market in markets.values():
        if (
            market.get("base") == base
            and market.get("quote") == quote
            and (market.get("swap") or market.get("contract"))
        ):
            return market["symbol"]
    return symbol


def make_exchange(name: str, timeout: Optional[int] = None):
    """按名称创建 ccxt 交易所实例（统一代理与合约配置）。"""
    exchange_config = {
        "enableRateLimit": True,
        "options": {"defaultType": "future"},
    }
    if timeout is not None:
        exchange_config["timeout"] = timeout
    proxies = ccxt_proxies()
    if proxies:
        exchange_config["proxies"] = proxies
    exchange_cls = getattr(ccxt, name)
    return exchange_cls(exchange_config)
