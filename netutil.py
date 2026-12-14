"""
出网工具：统一处理代理环境变量，兼容 httpx 新旧版本的代理参数名
（正式代码不写死代理，留空由环境变量控制）
"""
import inspect
import os

import httpx


def proxy_url() -> str | None:
    """读取系统代理环境变量（大小写都兼容）"""
    return (
        os.environ.get("https_proxy")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("http_proxy")
        or os.environ.get("HTTP_PROXY")
        or None
    )


def make_async_client(timeout: float | httpx.Timeout = 15.0, **kwargs) -> httpx.AsyncClient:
    """
    构造带代理的 AsyncClient。

    httpx 0.28 起把 `proxies=` 改名为 `proxy=`，这里按实际签名自动选择，
    避免因依赖版本差异在部署时炸掉。
    """
    proxy = proxy_url()
    params = inspect.signature(httpx.AsyncClient.__init__).parameters

    if proxy:
        if "proxy" in params:
            kwargs["proxy"] = proxy
        elif "proxies" in params:
            kwargs["proxies"] = {"http://": proxy, "https://": proxy}

    kwargs.setdefault("timeout", timeout)
    return httpx.AsyncClient(**kwargs)


def ccxt_proxies() -> dict | None:
    """ccxt（基于 requests）使用的 proxies 字典"""
    proxy = proxy_url()
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}
