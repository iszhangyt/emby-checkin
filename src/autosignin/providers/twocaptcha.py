"""
2Captcha API v2 异步打码客户端（https://2captcha.com/api-docs）

基于项目统一的异步 HTTP 客户端（httpx / RetryAsyncClient）实现，无需同步阻塞的 requests SDK。

官方 API v2 协议要点：
- 创建任务：POST {base_url}/createTask
  - 无代理 Turnstile：type="TurnstileTaskProxyless"（websiteURL / websiteKey / 可选 userAgent / action / data）
  - 带代理 Turnstile：type="TurnstileTask"（额外传 proxyType / proxyAddress / proxyPort / proxyLogin / proxyPassword）
- 轮询结果：POST {base_url}/getTaskResult（官方推荐每 3~5 秒轮询一次，直到 status=="ready"）
- 查询余额：POST {base_url}/getBalance
- 计费规则：仅成功返回 solution 时扣费；ERROR_CAPTCHA_UNSOLVABLE 等失败自动退费
"""
import asyncio
import logging
import time
from typing import Any, Optional
from urllib.parse import unquote, urlparse

import httpx

from ..core.http_client import RetryAsyncClient
from .captcha import (
    BalanceInfo,
    CaptchaAuthError,
    CaptchaBackendError,
    CaptchaBalanceError,
    CaptchaForbiddenError,
    CaptchaRateLimitError,
    CaptchaSolveError,
    CaptchaSolver,
    CaptchaSolverError,
    CaptchaTimeoutError,
    TurnstileSolution,
)

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.2captcha.com"
DEFAULT_TIMEOUT = 120
DEFAULT_POLL_INTERVAL = 5.0
DEFAULT_MAX_RETRIES = 2

# 2Captcha 官方 API v2 错误码分类映射
_AUTH_ERROR_CODES = frozenset({
    "ERROR_KEY_DOES_NOT_EXIST",
    "ERROR_WRONG_USER_KEY",
})
_BALANCE_ERROR_CODES = frozenset({
    "ERROR_ZERO_BALANCE",
})
_FORBIDDEN_ERROR_CODES = frozenset({
    "ERROR_IP_NOT_ALLOWED",
    "ERROR_IP_BLOCKED",
    "ERROR_ACCOUNT_SUSPENDED",
    "ERROR_TASK_NOT_SUPPORTED",
    "ERROR_METHOD_CALL",
})
_RATE_LIMIT_ERROR_CODES = frozenset({
    "ERROR_NO_SLOT_AVAILABLE",
    "MAX_USER_TURN",
})
_BACKEND_ERROR_CODES = frozenset({
    "ERROR_INTERNAL_SERVER_ERROR",
    "ERROR_SERVICE_UNAVAILABLE",
})
_SUPPORTED_PROXY_TYPES = frozenset({"http", "socks4", "socks5"})


class TwoCaptchaClient(CaptchaSolver):
    """2Captcha API v2 异步客户端"""

    provider_name = "2captcha"
    supports_challenge = False
    supports_hcaptcha = False

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: int = DEFAULT_TIMEOUT,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        max_retries: int = DEFAULT_MAX_RETRIES,
        proxy: str = "",
        http_client: Optional[RetryAsyncClient] = None,
    ):
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise ValueError("2Captcha api_key 不能为空")

        self.api_key = cleaned_key
        self.base_url = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        self.timeout = max(5, int(timeout))
        self.poll_interval = max(0.5, float(poll_interval))
        self.max_retries = max(0, int(max_retries))
        self.proxy = (proxy or "").strip()
        self._http_client = http_client

    async def solve_turnstile(
        self,
        site_key: str,
        url: str,
        *,
        action: Optional[str] = None,
        cdata: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> TurnstileSolution:
        """提交 TurnstileTaskProxyless / TurnstileTask 并异步轮询直到拿到 token"""
        started = time.monotonic()
        deadline = started + self.timeout

        task = self._build_turnstile_task(
            site_key=site_key,
            url=url,
            action=action,
            cdata=cdata,
            user_agent=user_agent,
        )
        task_id = await self._create_task(task, deadline=deadline)
        logger.info("2Captcha 已创建 Turnstile 任务: taskId=%s (%s)", task_id, task["type"])

        result_data = await self._poll_task_result(task_id, deadline=deadline, task_label="Turnstile")
        solution = result_data.get("solution")
        if not isinstance(solution, dict):
            raise CaptchaSolveError("2Captcha 返回 ready 但缺少 solution 对象")

        token = solution.get("token") or solution.get("code")
        if not isinstance(token, str) or not token.strip():
            raise CaptchaSolveError("2Captcha 返回 ready 但缺少有效的 token 字段")

        solved_ua = str(solution.get("userAgent") or "").strip()
        cost = _safe_float(result_data.get("cost"))
        elapsed_ms = int((time.monotonic() - started) * 1000)

        logger.info(
            "2Captcha Turnstile 求解成功 (taskId=%s, 耗时=%dms, 费用=$%.5f)",
            task_id,
            elapsed_ms,
            cost,
        )
        return TurnstileSolution(
            token=token.strip(),
            user_agent=solved_ua,
            cost=cost,
            solve_time_ms=elapsed_ms,
            type="turnstile",
        )

    async def get_balance(self) -> BalanceInfo:
        """调用 POST /getBalance 查询账户余额"""
        data = await self._post_json("/getBalance", {"clientKey": self.api_key}, timeout=20.0)
        _raise_if_api_error(data)
        if "balance" not in data:
            raise CaptchaSolveError("2Captcha 余额响应缺少 balance 字段")
        return BalanceInfo(balance=_safe_float(data.get("balance")), currency="USD")

    def _build_turnstile_task(
        self,
        *,
        site_key: str,
        url: str,
        action: Optional[str],
        cdata: Optional[str],
        user_agent: Optional[str],
    ) -> dict[str, Any]:
        task: dict[str, Any] = {
            "type": "TurnstileTaskProxyless",
            "websiteURL": url.split("#", 1)[0],
            "websiteKey": site_key.strip(),
        }
        if user_agent and user_agent.strip():
            task["userAgent"] = user_agent.strip()
        if action:
            task["action"] = action
        if cdata:
            task["data"] = cdata

        if self.proxy:
            proxy_fields = _parse_2captcha_proxy(self.proxy)
            task["type"] = "TurnstileTask"
            task.update(proxy_fields)
        return task

    async def _create_task(self, task: dict[str, Any], *, deadline: float) -> Any:
        payload = {"clientKey": self.api_key, "task": task}
        backoff = max(self.poll_interval, 3.0)

        for attempt in range(self.max_retries + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CaptchaTimeoutError(f"2Captcha 创建任务超时 ({self.timeout}s)")

            try:
                data = await self._post_json(
                    "/createTask",
                    payload,
                    timeout=min(30.0, remaining),
                )
            except (CaptchaTimeoutError, CaptchaBackendError, CaptchaSolverError) as exc:
                if isinstance(exc, (CaptchaAuthError, CaptchaBalanceError, CaptchaForbiddenError, CaptchaSolveError)):
                    raise
                if attempt < self.max_retries:
                    delay = min(backoff, max(0.1, deadline - time.monotonic()))
                    logger.warning(
                        "2Captcha createTask 异常 (%s)，%.1fs 后重试 (%d/%d)",
                        exc,
                        delay,
                        attempt + 1,
                        self.max_retries,
                    )
                    await asyncio.sleep(delay)
                    backoff = min(backoff * 2.0, 20.0)
                    continue
                raise

            error_id = data.get("errorId", 0)
            if error_id == 0:
                task_id = data.get("taskId")
                if task_id is None:
                    raise CaptchaSolveError("2Captcha createTask 成功但未返回 taskId")
                return task_id

            err_code = str(data.get("errorCode") or "").strip().upper()
            if (err_code in _RATE_LIMIT_ERROR_CODES or err_code in _BACKEND_ERROR_CODES) and attempt < self.max_retries:
                delay = min(backoff, max(0.1, deadline - time.monotonic()))
                logger.warning(
                    "2Captcha createTask 返回 %s，%.1fs 后重试 (%d/%d)",
                    err_code,
                    delay,
                    attempt + 1,
                    self.max_retries,
                )
                await asyncio.sleep(delay)
                backoff = min(backoff * 2.0, 20.0)
                continue

            _raise_if_api_error(data)

        raise CaptchaSolverError("2Captcha 创建任务失败：超出最大重试次数")

    async def _poll_task_result(
        self,
        task_id: Any,
        *,
        deadline: float,
        task_label: str = "Turnstile",
    ) -> dict[str, Any]:
        payload = {"clientKey": self.api_key, "taskId": task_id}
        consecutive_net_errors = 0

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CaptchaTimeoutError(f"2Captcha 轮询 {task_label} 结果超时 ({self.timeout}s)")

            is_final_check = remaining <= self.poll_interval
            if not is_final_check:
                await asyncio.sleep(self.poll_interval)
            else:
                # 剩余不足一个轮询周期时，预留最多 2 秒给最后一次 getTaskResult 确认，不浪费已解好的 token
                wait_sec = max(0.0, remaining - 2.0)
                if wait_sec > 0:
                    await asyncio.sleep(wait_sec)

            req_timeout = min(20.0, max(3.0, deadline - time.monotonic()))
            try:
                data = await self._post_json(
                    "/getTaskResult",
                    payload,
                    timeout=req_timeout,
                )
                consecutive_net_errors = 0
            except (CaptchaTimeoutError, CaptchaBackendError, CaptchaSolverError) as exc:
                if isinstance(exc, (CaptchaAuthError, CaptchaBalanceError, CaptchaForbiddenError, CaptchaSolveError)):
                    raise
                consecutive_net_errors += 1
                if not is_final_check and consecutive_net_errors <= max(2, self.max_retries) and time.monotonic() < deadline:
                    logger.warning("2Captcha getTaskResult 轮询抖动 (%s)，下一周期重试...", exc)
                    continue
                raise

            _raise_if_api_error(data)
            status = str(data.get("status") or "").strip().lower()
            if status == "ready":
                return data
            if status in ("processing", "idle", ""):
                if is_final_check:
                    raise CaptchaTimeoutError(f"2Captcha 轮询 {task_label} 结果超时 ({self.timeout}s)")
                continue
            raise CaptchaSolveError(f"2Captcha getTaskResult 返回未知状态: {status}")

    async def _post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: float,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "autosignin-2captcha/1.0",
        }
        http = self._http_client or RetryAsyncClient(timeout=timeout, max_retries=0)
        try:
            response = await http.request(
                "POST",
                url,
                headers=headers,
                json=payload,
                timeout=timeout,
                retry_on_status=False,
                retry_on_error=False,
            )
        except httpx.TimeoutException as exc:
            raise CaptchaTimeoutError(f"2Captcha {path} 请求超时") from exc
        except httpx.TransportError as exc:
            raise CaptchaSolverError(f"2Captcha {path} 网络传输异常: {exc}") from exc

        if response.status_code == 429:
            raise CaptchaRateLimitError("2Captcha HTTP 429 频率限制", status_code=429)
        if response.status_code >= 500:
            snippet = " ".join(response.text.split())[:150]
            detail = f"2Captcha 服务端异常 (HTTP {response.status_code})"
            if snippet:
                detail = f"{detail}: {snippet}"
            raise CaptchaBackendError(
                detail,
                status_code=response.status_code,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise CaptchaSolveError(
                f"2Captcha 返回非 JSON 响应 (HTTP {response.status_code}): {response.text[:200]}",
                status_code=response.status_code,
            ) from exc

        if not isinstance(data, dict):
            raise CaptchaSolveError("2Captcha 响应非 JSON 对象", status_code=response.status_code)

        # 防护：若中间网关/代理返回非 2Captcha 结构的 HTTP 4xx JSON（无 errorId），立即按状态码报错
        if response.status_code >= 400 and not data.get("errorId"):
            msg = str(data.get("message") or data.get("error") or f"HTTP {response.status_code}").strip()
            if response.status_code == 401:
                raise CaptchaAuthError(msg, status_code=401)
            if response.status_code == 403:
                raise CaptchaForbiddenError(msg, status_code=403)
            raise CaptchaSolverError(
                f"2Captcha 接口返回 HTTP {response.status_code}: {msg}",
                status_code=response.status_code,
            )
        return data


def _raise_if_api_error(data: dict[str, Any]) -> None:
    """将 2Captcha API v2 的 errorId/errorCode 映射为统一异常"""
    error_id = data.get("errorId", 0)
    if not error_id:
        return

    code = str(data.get("errorCode") or "").strip().upper()
    desc = str(data.get("errorDescription") or "").strip()
    message = f"{code}: {desc}" if (code and desc) else (desc or code or f"errorId={error_id}")

    if code in _AUTH_ERROR_CODES:
        raise CaptchaAuthError(message, error_code=code)
    if code in _BALANCE_ERROR_CODES:
        raise CaptchaBalanceError(message, error_code=code)
    if code in _FORBIDDEN_ERROR_CODES:
        raise CaptchaForbiddenError(message, error_code=code)
    if code in _RATE_LIMIT_ERROR_CODES:
        raise CaptchaRateLimitError(message, error_code=code)
    if code in _BACKEND_ERROR_CODES:
        raise CaptchaBackendError(message, error_code=code)
    raise CaptchaSolveError(message, error_code=code)


def _parse_2captcha_proxy(proxy_url: str) -> dict[str, Any]:
    """将标准代理 URI（如 http://user:pass@host:8080 或 socks5://host:1080）解析为 2Captcha TurnstileTask 字段"""
    try:
        parsed = urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
        port = parsed.port
    except ValueError as exc:
        raise CaptchaSolveError(
            "2Captcha 代理地址格式无效（端口必须为 1~65535 整数），应为 protocol://[user:pass@]host:port"
        ) from exc

    scheme = (parsed.scheme or "http").lower()
    if scheme == "https":
        scheme = "http"
    if scheme not in _SUPPORTED_PROXY_TYPES:
        raise CaptchaSolveError(f"2Captcha 不支持的代理协议: {scheme}（仅支持 http / socks4 / socks5）")
    if not parsed.hostname or port is None or not (1 <= int(port) <= 65535):
        raise CaptchaSolveError("2Captcha 代理地址格式无效，应为 protocol://[user:pass@]host:port")

    fields: dict[str, Any] = {
        "proxyType": scheme,
        "proxyAddress": parsed.hostname,
        "proxyPort": int(port),
    }
    if parsed.username is not None:
        fields["proxyLogin"] = unquote(parsed.username)
    if parsed.password is not None:
        fields["proxyPassword"] = unquote(parsed.password)
    return fields


def _safe_float(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
