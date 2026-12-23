"""
带重试与统一超时管理的异步 HTTP 客户端封装

为 AI 视觉调用、Mini App API、独立 HTTP 签到服务以及多渠道通知推送
提供一致的超时控制与指数退避重试能力。
"""
import asyncio
import logging
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

# 需要重试的瞬时 HTTP 状态码
RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


class RetryAsyncClient:
    """支持指数退避重试的异步 HTTP 客户端封装"""

    def __init__(
        self,
        timeout: float = 30.0,
        max_retries: int = 2,
        backoff_base: float = 1.0,
        headers: Optional[dict[str, str]] = None,
    ):
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.backoff_base = backoff_base
        self._default_headers = headers or {}
        self._client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "RetryAsyncClient":
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                headers=self._default_headers,
            )
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """关闭底层连接池"""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def clear_domain_cookies(self, url_or_host: str) -> None:
        """
        定向清理共享底层连接池中属于指定域名的 Cookie（不影响其他域名的 Cookie）

        用于多账号复用同一 RetryAsyncClient 访问依赖 Cookie 鉴权的站点时，
        防止账号间串号或残留失效会话。

        Args:
            url_or_host: 目标完整 URL（如 https://example.com/api）或裸域名（如 example.com）
        """
        if self._client is None or not url_or_host:
            return

        jar = getattr(self._client, "cookies", None)
        if jar is None:
            return

        raw = url_or_host.strip()
        parsed = urlparse(raw if "://" in raw else f"https://{raw}")
        host = (parsed.hostname or "").lower()
        if not host:
            return

        cookie_jar = getattr(jar, "jar", None)
        if cookie_jar is not None:
            to_remove = []
            for cookie in list(cookie_jar):
                c_domain = (getattr(cookie, "domain", "") or "").lstrip(".").lower()
                if c_domain == host or (c_domain and host.endswith(f".{c_domain}")):
                    to_remove.append((cookie.domain, cookie.path, cookie.name))
            for domain, path, name in to_remove:
                try:
                    cookie_jar.clear(domain=domain, path=path, name=name)
                except KeyError:
                    pass
        elif hasattr(jar, "clear"):
            jar.clear()

    async def request(
        self,
        method: str,
        url: str,
        *,
        retry_on_status: bool = True,
        retry_on_error: bool = True,
        **kwargs: Any,
    ) -> httpx.Response:
        """
        发送异步 HTTP 请求，遇到网络异常、超时或可重试状态码时自动指数退避重试

        Args:
            method: HTTP 方法（GET/POST 等）
            url: 请求目标地址
            retry_on_status: 是否对 408/429/5xx 状态码进行重试
            retry_on_error: 是否对超时与网络传输异常进行重试
            **kwargs: 透传给 httpx.AsyncClient.request 的其他参数
        """
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(
            timeout=self.timeout,
            headers=self._default_headers,
        )

        last_exc: Optional[Exception] = None
        try:
            for attempt in range(self.max_retries + 1):
                try:
                    response = await client.request(method, url, **kwargs)
                    if (
                        retry_on_status
                        and response.status_code in RETRYABLE_STATUS_CODES
                        and attempt < self.max_retries
                    ):
                        delay = self.backoff_base * (2**attempt)
                        logger.warning(
                            "HTTP %s %s 返回状态码 %s，将在 %.1fs 后重试 (%d/%d)",
                            method,
                            url,
                            response.status_code,
                            delay,
                            attempt + 1,
                            self.max_retries,
                        )
                        await asyncio.sleep(delay)
                        continue
                    return response
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_exc = exc
                    if not retry_on_error or attempt >= self.max_retries:
                        raise
                    delay = self.backoff_base * (2**attempt)
                    logger.warning(
                        "HTTP %s %s 请求异常 (%s)，将在 %.1fs 后重试 (%d/%d)",
                        method,
                        url,
                        exc,
                        delay,
                        attempt + 1,
                        self.max_retries,
                    )
                    await asyncio.sleep(delay)

            assert last_exc is not None
            raise last_exc
        finally:
            if owns_client:
                await client.aclose()

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        """发送 GET 请求"""
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        """发送 POST 请求"""
        return await self.request("POST", url, **kwargs)
