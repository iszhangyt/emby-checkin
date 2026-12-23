"""
NSLSolver 验证码与反爬挑战求解能力提供者

基于项目统一的异步 HTTP 客户端（httpx / RetryAsyncClient）直接调用 NSLSolver REST API，
无需额外引入 requests 或 aiohttp 依赖。

官方协议要点（对齐 NSLSolver/NSLSolver-SDK-Python）：
- 求解端点：POST {base_url}/solve（同步直出结果，无需轮询）
- 余额端点：GET  {base_url}/balance
- 鉴权请求头：X-API-Key: <api_key>
- 错误状态码：
  - 400: 请求参数或求解失败（不扣费，不重试）
  - 401: API Key 缺失或无效（不重试）
  - 402: 账户余额不足（不重试）
  - 403: 验证类型无权使用或超限（不重试）
  - 429: 触发频率限制（可指数退避重试）
  - 503: 后端服务暂不可用（不扣费，可指数退避重试）
"""
import asyncio
from dataclasses import dataclass, field
import logging
from typing import Any, Optional

import httpx

from ..core.config import NSLSolverConfig
from ..core.http_client import RetryAsyncClient

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.nslsolver.com"
DEFAULT_TIMEOUT = 120
DEFAULT_MAX_RETRIES = 2
_INITIAL_BACKOFF = 1.0
_MAX_BACKOFF = 30.0
_RETRYABLE_STATUS_CODES = frozenset({429, 503})


class NSLSolverError(RuntimeError):
    """NSLSolver API 调用异常基类"""

    def __init__(self, message: str, *, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


class NSLSolverAuthError(NSLSolverError):
    """API Key 无效或缺失 (HTTP 401)"""


class NSLSolverBalanceError(NSLSolverError):
    """账户余额不足 (HTTP 402)"""


class NSLSolverForbiddenError(NSLSolverError):
    """验证类型无权调用或达到额度限制 (HTTP 403)"""


class NSLSolverRateLimitError(NSLSolverError):
    """触发频率限制 (HTTP 429)"""


class NSLSolverBackendError(NSLSolverError):
    """后端服务暂不可用 (HTTP 503)"""


class NSLSolverSolveError(NSLSolverError):
    """请求参数错误或求解失败 (HTTP 400 / 响应异常)"""


class NSLSolverTimeoutError(NSLSolverError):
    """请求或求解超时"""


@dataclass(frozen=True)
class TurnstileSolution:
    """Cloudflare Turnstile 求解结果"""

    token: str
    cost: float = 0.0
    solve_time_ms: Optional[int] = None
    type: str = "turnstile"


@dataclass(frozen=True)
class ChallengeSolution:
    """Cloudflare 全页质询求解结果"""

    cookies: dict[str, str]
    user_agent: str
    token: Optional[str] = None
    cost: float = 0.0
    type: str = "challenge"

    @property
    def cf_clearance(self) -> Optional[str]:
        return self.cookies.get("cf_clearance")


@dataclass(frozen=True)
class BalanceInfo:
    """NSLSolver 账户余额信息"""

    balance: float
    currency: str = "USD"
    extra: dict[str, Any] = field(default_factory=dict)


class NSLSolverClient:
    """NSLSolver 异步 HTTP API 客户端"""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: int = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        proxy: str = "",
        http_client: Optional[RetryAsyncClient] = None,
    ):
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise ValueError("NSLSolver api_key 不能为空")

        self.api_key = cleaned_key
        self.base_url = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        self.timeout = max(5, int(timeout))
        self.max_retries = max(0, int(max_retries))
        self.proxy = (proxy or "").strip()
        self._http_client = http_client

    def _build_headers(self) -> dict[str, str]:
        return {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "autosignin-nslsolver/1.0",
        }

    async def solve_turnstile(
        self,
        site_key: str,
        url: str,
        *,
        action: Optional[str] = None,
        cdata: Optional[str] = None,
    ) -> TurnstileSolution:
        """求解 Cloudflare Turnstile，返回一次性 token"""
        payload: dict[str, Any] = {
            "type": "turnstile",
            "site_key": site_key.strip(),
            "url": url.split("#", 1)[0],
        }
        if action:
            payload["action"] = action
        if cdata:
            payload["cdata"] = cdata

        data = await self._request("POST", "/solve", json_body=payload)
        token = data.get("token")
        if not isinstance(token, str) or not token.strip():
            raise NSLSolverSolveError("NSLSolver 响应缺少有效的 token 字段", status_code=200)

        raw_ms = data.get("solve_time_ms")
        solve_time_ms = int(raw_ms) if isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool) else None
        cost = _safe_float(data.get("cost"))

        logger.info(
            "NSLSolver Turnstile 求解成功 (耗时=%sms, 费用=$%.4f)",
            solve_time_ms if solve_time_ms is not None else "N/A",
            cost,
        )
        return TurnstileSolution(
            token=token.strip(),
            cost=cost,
            solve_time_ms=solve_time_ms,
            type=str(data.get("type") or "turnstile"),
        )

    async def solve_challenge(
        self,
        url: str,
        *,
        proxy: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> ChallengeSolution:
        """求解 Cloudflare 全页 5 秒盾，返回 cookies（含 cf_clearance）与 user_agent（必填 proxy）"""
        effective_proxy = (proxy if proxy is not None else self.proxy).strip()
        if not effective_proxy:
            raise NSLSolverSolveError("NSLSolver challenge 模式必须提供 proxy 参数")

        payload: dict[str, Any] = {
            "type": "challenge",
            "url": url.split("#", 1)[0],
            "proxy": effective_proxy,
        }
        if user_agent:
            payload["user_agent"] = user_agent

        data = await self._request("POST", "/solve", json_body=payload)
        raw_cookies = data.get("cookies")
        cookies: dict[str, str] = {}
        if isinstance(raw_cookies, dict):
            for k, v in raw_cookies.items():
                if k and v is not None:
                    cookies[str(k)] = str(v)

        ua = str(data.get("user_agent") or "").strip()
        raw_token = data.get("token")
        token = raw_token.strip() if isinstance(raw_token, str) and raw_token.strip() else None
        cost = _safe_float(data.get("cost"))

        logger.info("NSLSolver Challenge 求解成功 (cookies=%d, 费用=$%.4f)", len(cookies), cost)
        return ChallengeSolution(
            cookies=cookies,
            user_agent=ua,
            token=token,
            cost=cost,
            type=str(data.get("type") or "challenge"),
        )

    async def get_balance(self) -> BalanceInfo:
        """查询当前 API Key 账户余额"""
        data = await self._request("GET", "/balance")
        if "balance" not in data:
            raise NSLSolverSolveError("NSLSolver 余额响应缺少 balance 字段", status_code=200)

        known_keys = {"success", "balance", "currency"}
        extra = {k: v for k, v in data.items() if k not in known_keys}
        return BalanceInfo(
            balance=_safe_float(data.get("balance")),
            currency=str(data.get("currency") or "USD"),
            extra=extra,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """发送请求并对 429/503/传输异常做指数退避重试（400/401/402/403 立即失败不重试）"""
        url = f"{self.base_url}{path}"
        headers = self._build_headers()
        http = self._http_client or RetryAsyncClient(timeout=float(self.timeout), max_retries=0)
        backoff = _INITIAL_BACKOFF

        for attempt in range(self.max_retries + 1):
            try:
                kwargs: dict[str, Any] = {
                    "headers": headers,
                    "timeout": float(self.timeout),
                    "retry_on_status": False,
                    "retry_on_error": False,
                }
                if json_body is not None:
                    kwargs["json"] = json_body

                response = await http.request(method, url, **kwargs)
            except httpx.TimeoutException as exc:
                if attempt < self.max_retries:
                    delay = min(backoff, _MAX_BACKOFF)
                    logger.warning(
                        "NSLSolver %s %s 超时，%.1fs 后重试 (%d/%d)",
                        method,
                        path,
                        delay,
                        attempt + 1,
                        self.max_retries,
                    )
                    await asyncio.sleep(delay)
                    backoff *= 2.0
                    continue
                raise NSLSolverTimeoutError(
                    f"NSLSolver 请求超时 ({self.timeout}s)"
                ) from exc
            except httpx.TransportError as exc:
                if attempt < self.max_retries:
                    delay = min(backoff, _MAX_BACKOFF)
                    logger.warning(
                        "NSLSolver %s %s 网络异常 (%s)，%.1fs 后重试 (%d/%d)",
                        method,
                        path,
                        exc,
                        delay,
                        attempt + 1,
                        self.max_retries,
                    )
                    await asyncio.sleep(delay)
                    backoff *= 2.0
                    continue
                raise NSLSolverError(f"NSLSolver 网络传输异常: {exc}") from exc

            if response.status_code == 200:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise NSLSolverSolveError(
                        f"NSLSolver 返回非 JSON 响应 (HTTP 200): {response.text[:200]}",
                        status_code=200,
                    ) from exc
                if not isinstance(data, dict):
                    raise NSLSolverSolveError("NSLSolver 响应非 JSON 对象", status_code=200)
                if data.get("success") is False:
                    err_msg = _extract_error_message(data, response.text)
                    raise NSLSolverSolveError(err_msg, status_code=200)
                return data

            if response.status_code in _RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                delay = min(backoff, _MAX_BACKOFF)
                logger.warning(
                    "NSLSolver %s %s 返回 HTTP %d，%.1fs 后重试 (%d/%d)",
                    method,
                    path,
                    response.status_code,
                    delay,
                    attempt + 1,
                    self.max_retries,
                )
                await asyncio.sleep(delay)
                backoff *= 2.0
                continue

            self._raise_for_status(response)

        raise NSLSolverError("NSLSolver 请求失败：超出最大重试次数")

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        try:
            body: Any = response.json()
        except ValueError:
            body = {}
        message = _extract_error_message(body, response.text)
        status = response.status_code

        exc_map: dict[int, type[NSLSolverError]] = {
            400: NSLSolverSolveError,
            401: NSLSolverAuthError,
            402: NSLSolverBalanceError,
            403: NSLSolverForbiddenError,
            429: NSLSolverRateLimitError,
            503: NSLSolverBackendError,
        }
        exc_cls = exc_map.get(status, NSLSolverError)
        raise exc_cls(message or f"HTTP {status}", status_code=status)


def _extract_error_message(body: Any, fallback_text: str) -> str:
    if isinstance(body, dict):
        for key in ("error", "message", "detail"):
            val = body.get(key)
            if val is not None and str(val).strip():
                return str(val).strip()
    return fallback_text.strip()[:200]


def _safe_float(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def create_nslsolver_client(
    config: NSLSolverConfig,
    *,
    http_client: Optional[RetryAsyncClient] = None,
) -> Optional[NSLSolverClient]:
    """根据配置构建 NSLSolver 客户端；未配置 api_key 时返回 None"""
    if not config.api_key:
        return None
    return NSLSolverClient(
        api_key=config.api_key,
        base_url=config.base_url,
        timeout=config.timeout,
        max_retries=config.max_retries,
        proxy=config.proxy,
        http_client=http_client,
    )
