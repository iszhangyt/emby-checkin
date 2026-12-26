"""2Captcha API v2 异步 Provider 与统一 CaptchaSolver 工厂单元测试。"""
import json

import httpx
import pytest

from autosignin.core.config import CaptchaSolverConfig
from autosignin.core.http_client import RetryAsyncClient
from autosignin.providers.captcha import (
    CaptchaAuthError,
    CaptchaBalanceError,
    CaptchaForbiddenError,
    CaptchaRateLimitError,
    CaptchaSolveError,
    CaptchaTimeoutError,
    create_captcha_solver,
)
from autosignin.providers.twocaptcha import TwoCaptchaClient


async def test_2captcha_turnstile_proxyless_poll_and_balance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("autosignin.providers.twocaptcha.asyncio.sleep", fast_sleep)

    poll_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_calls
        body = json.loads(request.content.decode("utf-8"))
        assert body["clientKey"] == "2cap-key-123"
        if request.url.path == "/createTask":
            assert body["task"] == {
                "type": "TurnstileTaskProxyless",
                "websiteURL": "https://mambo-hachimi.biliblili.uk/telegram-miniapp",
                "websiteKey": "0x4AAAAAAB5_0tUcL7Homqv5",
                "userAgent": "Mozilla/5.0 Chrome/131",
                "action": "checkin",
                "data": "c-data-1",
            }
            return httpx.Response(200, json={"errorId": 0, "taskId": 987654321})
        if request.url.path == "/getTaskResult":
            assert body["taskId"] == 987654321
            poll_calls += 1
            if poll_calls == 1:
                return httpx.Response(200, json={"errorId": 0, "status": "processing"})
            return httpx.Response(
                200,
                json={
                    "errorId": 0,
                    "status": "ready",
                    "solution": {
                        "token": "0.2cap_solved_token_xyz",
                        "userAgent": "Mozilla/5.0 WorkerChrome/132",
                    },
                    "cost": "0.00145",
                },
            )
        if request.url.path == "/getBalance":
            return httpx.Response(200, json={"errorId": 0, "balance": 8.75})
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=2, backoff_base=0.01)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = TwoCaptchaClient("2cap-key-123", poll_interval=1.0, max_retries=0, http_client=http)

    sol = await client.solve_turnstile(
        site_key="0x4AAAAAAB5_0tUcL7Homqv5",
        url="https://mambo-hachimi.biliblili.uk/telegram-miniapp#tab",
        action="checkin",
        cdata="c-data-1",
        user_agent="Mozilla/5.0 Chrome/131",
    )
    assert poll_calls == 2
    assert sol.token == "0.2cap_solved_token_xyz"
    assert sol.user_agent == "Mozilla/5.0 WorkerChrome/132"
    assert sol.cost == pytest.approx(0.00145)

    bal = await client.get_balance()
    assert bal.balance == pytest.approx(8.75)
    assert bal.currency == "USD"

    await http.aclose()


async def test_2captcha_turnstile_with_proxy_uses_turnstile_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("autosignin.providers.twocaptcha.asyncio.sleep", fast_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if request.url.path == "/createTask":
            assert body["task"] == {
                "type": "TurnstileTask",
                "websiteURL": "https://example.com/sign",
                "websiteKey": "0x4KEY",
                "proxyType": "socks5",
                "proxyAddress": "10.0.0.5",
                "proxyPort": 1080,
                "proxyLogin": "u1",
                "proxyPassword": "p@1",
            }
            return httpx.Response(200, json={"errorId": 0, "taskId": 100})
        return httpx.Response(
            200,
            json={"errorId": 0, "status": "ready", "solution": {"token": "0.proxy_tok"}},
        )

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = TwoCaptchaClient(
        "k",
        proxy="socks5://u1:p%401@10.0.0.5:1080",
        poll_interval=0.5,
        http_client=http,
    )
    sol = await client.solve_turnstile("0x4KEY", "https://example.com/sign")
    await http.aclose()
    assert sol.token == "0.proxy_tok"


@pytest.mark.parametrize(
    ("error_code", "expected_exc"),
    [
        ("ERROR_KEY_DOES_NOT_EXIST", CaptchaAuthError),
        ("ERROR_ZERO_BALANCE", CaptchaBalanceError),
        ("ERROR_IP_NOT_ALLOWED", CaptchaForbiddenError),
        ("ERROR_CAPTCHA_UNSOLVABLE", CaptchaSolveError),
    ],
)
async def test_2captcha_non_retryable_errors_fail_immediately(
    error_code: str,
    expected_exc: type[Exception],
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={"errorId": 1, "errorCode": error_code, "errorDescription": f"desc-{error_code}"},
        )

    http = RetryAsyncClient(timeout=5, max_retries=2, backoff_base=0.01)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = TwoCaptchaClient("k", max_retries=2, http_client=http)

    with pytest.raises(expected_exc) as exc_info:
        await client.solve_turnstile("0x4KEY", "https://example.com")
    await http.aclose()

    assert calls == 1
    assert error_code in str(exc_info.value)


async def test_2captcha_retries_no_slot_and_handles_timeout_without_double_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("autosignin.providers.twocaptcha.asyncio.sleep", fast_sleep)

    # 1. ERROR_NO_SLOT_AVAILABLE 重试一次后成功
    create_calls = 0

    def handler_slot(request: httpx.Request) -> httpx.Response:
        nonlocal create_calls
        if request.url.path == "/createTask":
            create_calls += 1
            if create_calls == 1:
                return httpx.Response(200, json={"errorId": 1, "errorCode": "ERROR_NO_SLOT_AVAILABLE"})
            return httpx.Response(200, json={"errorId": 0, "taskId": 555})
        return httpx.Response(
            200,
            json={"errorId": 0, "status": "ready", "solution": {"token": "0.after_slot"}},
        )

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler_slot))
    res = await TwoCaptchaClient("k", max_retries=1, poll_interval=0.5, http_client=http).solve_turnstile(
        "0x4KEY", "https://example.com"
    )
    await http.aclose()
    assert create_calls == 2
    assert res.token == "0.after_slot"

    # 2. 持续 ERROR_NO_SLOT_AVAILABLE 耗尽重试抛出 CaptchaRateLimitError
    http_rl = RetryAsyncClient(timeout=5, max_retries=0)
    http_rl._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"errorId": 1, "errorCode": "ERROR_NO_SLOT_AVAILABLE"})
        )
    )
    with pytest.raises(CaptchaRateLimitError):
        await TwoCaptchaClient("k", max_retries=1, http_client=http_rl).solve_turnstile("0x4KEY", "https://example.com")
    await http_rl.aclose()

    # 3. 即使底层 shared_http 带 max_retries=2，createTask 超时不发生双重放大
    to_hits = 0

    def raise_timeout(request: httpx.Request) -> httpx.Response:
        nonlocal to_hits
        to_hits += 1
        raise httpx.ReadTimeout("timeout", request=request)

    http_to = RetryAsyncClient(timeout=5, max_retries=2, backoff_base=0.01)
    http_to._client = httpx.AsyncClient(transport=httpx.MockTransport(raise_timeout))
    with pytest.raises(CaptchaTimeoutError):
        await TwoCaptchaClient("k", max_retries=1, http_client=http_to).solve_turnstile("0x4KEY", "https://example.com")
    await http_to.aclose()
    assert to_hits == 2


def test_create_captcha_solver_factory_dispatch() -> None:
    assert create_captcha_solver(CaptchaSolverConfig()) is None

    s1 = create_captcha_solver(CaptchaSolverConfig(provider="2captcha", api_key="k1"))
    assert s1 is not None and s1.provider_name == "2captcha" and s1.supports_challenge is False and s1.supports_hcaptcha is False

    s2 = create_captcha_solver(CaptchaSolverConfig(provider="nslsolver", api_key="k2"))
    assert s2 is not None and s2.provider_name == "nslsolver" and s2.supports_challenge is True and s2.supports_hcaptcha is False


async def test_builtin_providers_reject_unsupported_hcaptcha() -> None:
    # 2Captcha 官方已下线 hCaptcha Token API（/api-docs/hcaptcha 404），NSLSolver 亦不支持 hCaptcha
    for provider in ("2captcha", "nslsolver"):
        solver = create_captcha_solver(CaptchaSolverConfig(provider=provider, api_key="k"))
        assert solver is not None
        assert solver.supports_hcaptcha is False
        with pytest.raises(CaptchaForbiddenError):
            await solver.solve_hcaptcha("site-key-1", "https://emby.nebula-media.org/tg")

    # 2Captcha 遇 HTTP 500 时在异常中保留响应体摘要，便于排查服务端故障
    from autosignin.providers.captcha import CaptchaBackendError

    http_500 = RetryAsyncClient(timeout=5, max_retries=0)
    http_500._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="Internal   Error\nDetails"))
    )
    with pytest.raises(CaptchaBackendError) as exc_info:
        await TwoCaptchaClient("k", max_retries=0, http_client=http_500).solve_turnstile(
            "0x4KEY", "https://example.com"
        )
    await http_500.aclose()
    assert "Internal Error Details" in str(exc_info.value)


async def test_2captcha_invalid_proxy_port_gateway_403_and_final_poll_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("autosignin.providers.twocaptcha.asyncio.sleep", fast_sleep)

    # 1. 非法代理端口统一抛出 CaptchaSolveError，不泄露 ValueError
    for bad_proxy in ("http://127.0.0.1:abc", "http://127.0.0.1:99999", "ftp://127.0.0.1:8080"):
        with pytest.raises(CaptchaSolveError):
            await TwoCaptchaClient("k", proxy=bad_proxy).solve_turnstile("0x4KEY", "https://example.com")

    # 2. 中间网关返回 HTTP 403 且无 errorId 字段 -> 明确抛出 CaptchaForbiddenError
    http_403 = RetryAsyncClient(timeout=5, max_retries=0)
    http_403._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(403, json={"message": "Access denied by proxy"})
        )
    )
    with pytest.raises(CaptchaForbiddenError):
        await TwoCaptchaClient("k", max_retries=0, http_client=http_403).solve_turnstile(
            "0x4KEY", "https://example.com"
        )
    await http_403.aclose()

    # 3. 剩余时间不足 poll_interval 时，仍执行最后一次 getTaskResult 确认并成功拿到 token
    polled = 0

    def handler_final(request: httpx.Request) -> httpx.Response:
        nonlocal polled
        if request.url.path == "/createTask":
            return httpx.Response(200, json={"errorId": 0, "taskId": 777})
        polled += 1
        return httpx.Response(
            200,
            json={"errorId": 0, "status": "ready", "solution": {"token": "0.last_chance_ok"}},
        )

    http_final = RetryAsyncClient(timeout=5, max_retries=0)
    http_final._client = httpx.AsyncClient(transport=httpx.MockTransport(handler_final))
    # timeout=5 且 poll_interval=10（触发 remaining <= poll_interval 尾窗分支）
    sol = await TwoCaptchaClient("k", timeout=5, poll_interval=10.0, http_client=http_final).solve_turnstile(
        "0x4KEY", "https://example.com"
    )
    await http_final.aclose()
    assert polled == 1
    assert sol.token == "0.last_chance_ok"
