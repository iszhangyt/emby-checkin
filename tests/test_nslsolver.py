"""NSLSolver 异步 HTTP API Provider 单元测试。"""
import json

import httpx
import pytest

from autosignin.core.config import NSLSolverConfig
from autosignin.core.http_client import RetryAsyncClient
from autosignin.providers.nslsolver import (
    NSLSolverAuthError,
    NSLSolverBackendError,
    NSLSolverBalanceError,
    NSLSolverClient,
    NSLSolverForbiddenError,
    NSLSolverRateLimitError,
    NSLSolverSolveError,
    NSLSolverTimeoutError,
    create_nslsolver_client,
)


async def test_nslsolver_solve_turnstile_and_challenge_and_balance() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "nsl-key-123"
        if request.url.path == "/solve":
            body = json.loads(request.content.decode("utf-8"))
            if body["type"] == "turnstile":
                assert body == {
                    "type": "turnstile",
                    "site_key": "0x4AAAAAAB5_0tUcL7Homqv5",
                    "url": "https://mambo-hachimi.biliblili.uk/telegram-miniapp",
                    "action": "checkin",
                }
                # 对齐官方 SDK：200 响应不强制要求 success 字段
                return httpx.Response(
                    200,
                    json={
                        "type": "turnstile",
                        "token": "0.nsl_valid_token_abc",
                        "cost": 0.0008,
                        "solve_time_ms": 240,
                    },
                )
            if body["type"] == "challenge":
                assert body == {
                    "type": "challenge",
                    "url": "https://mambo-hachimi.biliblili.uk/telegram-miniapp",
                    "proxy": "http://u:p@1.2.3.4:8080",
                    "user_agent": "Mozilla/5.0 Custom",
                }
                return httpx.Response(
                    200,
                    json={
                        "type": "challenge",
                        "cookies": {"cf_clearance": "cf_val_888"},
                        "user_agent": "Mozilla/5.0 SolvedUA",
                        "cost": 0.001,
                    },
                )
        if request.url.path == "/balance":
            return httpx.Response(
                200,
                json={"balance": 12.5, "currency": "USD", "cpm_limit": 60},
            )
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = NSLSolverClient(
        "nsl-key-123",
        proxy="http://u:p@1.2.3.4:8080",
        max_retries=0,
        http_client=http,
    )

    ts = await client.solve_turnstile(
        site_key="0x4AAAAAAB5_0tUcL7Homqv5",
        url="https://mambo-hachimi.biliblili.uk/telegram-miniapp#checkin",
        action="checkin",
    )
    assert ts.token == "0.nsl_valid_token_abc"
    assert ts.cost == pytest.approx(0.0008)
    assert ts.solve_time_ms == 240

    ch = await client.solve_challenge(
        url="https://mambo-hachimi.biliblili.uk/telegram-miniapp",
        user_agent="Mozilla/5.0 Custom",
    )
    assert ch.cf_clearance == "cf_val_888"
    assert ch.user_agent == "Mozilla/5.0 SolvedUA"

    bal = await client.get_balance()
    assert bal.balance == pytest.approx(12.5)
    assert bal.currency == "USD"
    assert bal.extra == {"cpm_limit": 60}

    await http.aclose()


@pytest.mark.parametrize(
    ("status_code", "expected_exc"),
    [
        (400, NSLSolverSolveError),
        (401, NSLSolverAuthError),
        (402, NSLSolverBalanceError),
        (403, NSLSolverForbiddenError),
    ],
)
async def test_nslsolver_non_retryable_status_codes_fail_immediately(
    status_code: int,
    expected_exc: type[Exception],
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, json={"error": f"err-{status_code}"})

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = NSLSolverClient("key", max_retries=2, http_client=http)

    with pytest.raises(expected_exc) as exc_info:
        await client.solve_turnstile("sitekey", "https://example.com")
    await http.aclose()

    assert calls == 1  # 400/401/402/403 绝不重试
    assert f"err-{status_code}" in str(exc_info.value)


async def test_nslsolver_retries_429_and_503_and_handles_timeout_and_malformed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("autosignin.providers.nslsolver.asyncio.sleep", fast_sleep)

    # 1. 429 -> 503 -> 200 成功
    attempts = 0

    def handler_retry(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, json={"error": "rate limit"})
        if attempts == 2:
            return httpx.Response(503, json={"message": "backend busy"})
        return httpx.Response(200, json={"success": True, "token": "0.after_retry"})

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler_retry))
    client = NSLSolverClient("key", max_retries=2, http_client=http)
    res = await client.solve_turnstile("sk", "https://example.com")
    await http.aclose()
    assert attempts == 3
    assert res.token == "0.after_retry"

    # 2. 持续 429 / 503 耗尽重试后抛对应异常
    for code, exc_cls in ((429, NSLSolverRateLimitError), (503, NSLSolverBackendError)):
        http_err = RetryAsyncClient(timeout=5, max_retries=0)
        http_err._client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req, c=code: httpx.Response(c, json={"error": "busy"}))
        )
        c = NSLSolverClient("key", max_retries=1, http_client=http_err)
        with pytest.raises(exc_cls):
            await c.solve_turnstile("sk", "https://example.com")
        await http_err.aclose()

    # 3. 超时抛出 NSLSolverTimeoutError，且即使底层 shared_http 带 max_retries=2 也绝不发生双重嵌套重试
    timeout_hits = 0

    def raise_timeout(request: httpx.Request) -> httpx.Response:
        nonlocal timeout_hits
        timeout_hits += 1
        raise httpx.ReadTimeout("timeout", request=request)

    http_to = RetryAsyncClient(timeout=5, max_retries=2, backoff_base=0.01)
    http_to._client = httpx.AsyncClient(transport=httpx.MockTransport(raise_timeout))
    with pytest.raises(NSLSolverTimeoutError):
        await NSLSolverClient("key", max_retries=1, http_client=http_to).solve_turnstile(
            "sk", "https://example.com"
        )
    await http_to.aclose()
    assert timeout_hits == 2  # 仅按 NSLSolverClient.max_retries=1 发 1+1=2 次，绝非 (2+1)*(1+1)=6 次

    # 4. 200 缺 token 抛出 NSLSolverSolveError
    http_bad = RetryAsyncClient(timeout=5, max_retries=0)
    http_bad._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"success": True}))
    )
    with pytest.raises(NSLSolverSolveError):
        await NSLSolverClient("key", max_retries=0, http_client=http_bad).solve_turnstile(
            "sk", "https://example.com"
        )
    await http_bad.aclose()


def test_create_nslsolver_client_factory() -> None:
    assert create_nslsolver_client(NSLSolverConfig()) is None
    client = create_nslsolver_client(NSLSolverConfig(api_key="my-key", timeout=60))
    assert client is not None
    assert client.api_key == "my-key"
    assert client.timeout == 60
