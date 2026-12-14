"""外部纯 HTTP 签到服务（Lanerc 等）单元测试。"""
import json

import httpx
import pytest

from autosignin.core.config import AppConfig, ExternalServiceConfig, NotificationsConfig, SettingsConfig
from autosignin.core.engine import CheckinEngine
from autosignin.core.http_client import RetryAsyncClient
from autosignin.core.registry import discover_plugins, get_service_handler
from autosignin.core.result import CheckinStatus
from autosignin.services.http import lanerc as lanerc_mod
from autosignin.services.http.lanerc import LanercHandler


async def test_lanerc_three_checkins_success_and_waits_40s_between_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_sleeps: list[float] = []
    recorded_requests: list[tuple[str, dict[str, str], dict]] = []

    async def fake_sleep(seconds: float) -> None:
        recorded_sleeps.append(seconds)

    monkeypatch.setattr(lanerc_mod.asyncio, "sleep", fake_sleep)

    def http_handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append(
            (
                str(request.url),
                dict(request.headers),
                json.loads(request.content.decode("utf-8")),
            )
        )
        return httpx.Response(
            200,
            json={"code": 201, "data": "encrypted-payload", "msg": "Success"},
        )

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))

    cfg = ExternalServiceConfig(
        name="Lanerc",
        handler="lanerc",
        options={
            "baseurl": "https://api.example.test/",
            "authorization": "jwt-token-demo",
        },
    )
    result = await LanercHandler(cfg, http, timeout=5).run()
    await http.aclose()

    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 15
    assert result.points_unit == "金币"
    assert result.extra_info == {"进度": "3/3次"}
    assert len(recorded_requests) == 3
    # 3 次签到中间恰好等待 2 次，每次 40 秒
    assert recorded_sleeps == [40.0, 40.0]

    url, headers, body = recorded_requests[0]
    assert url == "https://api.example.test/app/user/coins"
    assert headers["authorization"] == "jwt-token-demo"
    assert headers["user-agent"] == "Dart/3.9 (dart:io)"
    assert body == {}


async def test_lanerc_already_reached_daily_limit_returns_already_signed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        recorded_sleeps.append(seconds)

    monkeypatch.setattr(lanerc_mod.asyncio, "sleep", fake_sleep)

    def http_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 400, "data": "", "msg": "今天已完成3次任务，明天再来吧～"},
        )

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))

    cfg = ExternalServiceConfig(
        name="Lanerc",
        handler="lanerc",
        options={"baseurl": "https://api.example.test", "authorization": "tok"},
    )
    result = await LanercHandler(cfg, http, timeout=5).run()
    await http.aclose()

    assert result.status == CheckinStatus.ALREADY_SIGNED
    assert result.points_earned is None
    assert result.extra_info == {"进度": "今日已满3次"}
    assert recorded_sleeps == []


async def test_lanerc_partial_success_then_limit_reached_counts_earned_coins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(lanerc_mod.asyncio, "sleep", fake_sleep)
    call_idx = 0

    def http_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            return httpx.Response(200, json={"code": 201, "data": "***", "msg": "Success"})
        return httpx.Response(
            200,
            json={"code": 400, "data": "", "msg": "今天已完成3次任务，明天再来吧～"},
        )

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))

    cfg = ExternalServiceConfig(
        name="Lanerc",
        handler="lanerc",
        options={"baseurl": "https://api.example.test", "authorization": "tok"},
    )
    result = await LanercHandler(cfg, http, timeout=5).run()
    await http.aclose()

    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 5
    assert result.extra_info == {"进度": "本次+1次(今日已满3次)"}
    assert call_idx == 2


async def test_lanerc_auth_failure_stops_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded_sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        recorded_sleeps.append(seconds)

    monkeypatch.setattr(lanerc_mod.asyncio, "sleep", fake_sleep)
    calls = 0

    def http_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"code": 401, "data": "", "msg": "无权限"})

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))

    cfg = ExternalServiceConfig(
        name="Lanerc",
        handler="lanerc",
        options={"baseurl": "https://api.example.test", "authorization": "expired"},
    )
    result = await LanercHandler(cfg, http, timeout=5).run()
    await http.aclose()

    assert result.status == CheckinStatus.FAILED
    assert result.error == "认证失败: 无权限"
    assert calls == 1
    assert recorded_sleeps == []


async def test_lanerc_timeout_after_partial_success_preserves_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(lanerc_mod.asyncio, "sleep", fake_sleep)
    calls = 0

    def http_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"code": 201, "data": "***", "msg": "Success"})
        raise httpx.ReadTimeout("read timeout", request=request)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))

    cfg = ExternalServiceConfig(
        name="Lanerc",
        handler="lanerc",
        options={"baseurl": "https://api.example.test", "authorization": "tok"},
    )
    result = await LanercHandler(cfg, http, timeout=5).run()
    await http.aclose()

    assert result.status == CheckinStatus.TIMEOUT
    assert result.points_earned == 5
    assert result.extra_info == {"进度": "1/3次(+5金币)"}


async def test_lanerc_invalid_options_returns_error() -> None:
    http = RetryAsyncClient(timeout=5, max_retries=0)

    res_no_url = await LanercHandler(
        ExternalServiceConfig(name="Lanerc", handler="lanerc", options={"authorization": "tok"}),
        http,
    ).run()
    assert res_no_url.status == CheckinStatus.ERROR

    res_no_auth = await LanercHandler(
        ExternalServiceConfig(
            name="Lanerc",
            handler="lanerc",
            options={"baseurl": "https://api.example.test"},
        ),
        http,
    ).run()
    assert res_no_auth.status == CheckinStatus.ERROR


async def test_lanerc_plugin_discovery_and_engine_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    discover_plugins(force=True)
    assert get_service_handler("lanerc", expected_channel="http") is LanercHandler

    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(lanerc_mod.asyncio, "sleep", fake_sleep)

    def http_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 201, "data": "***", "msg": "Success"})

    class _MockRetryClient(RetryAsyncClient):
        async def __aenter__(self) -> "_MockRetryClient":
            self._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
            return self

    cfg = AppConfig(
        settings=SettingsConfig(timeout=5, interval=0.0, http_retries=0),
        external_services=[
            ExternalServiceConfig(
                name="Lanerc",
                handler="lanerc",
                options={"baseurl": "https://api.example.test", "authorization": "tok"},
            )
        ],
        notifications=NotificationsConfig(enabled=False),
    )

    report = await CheckinEngine(config=cfg, http_client_factory=_MockRetryClient).run(
        send_notifications=False
    )
    assert report.total_count == 1
    assert report.success_count == 1
    assert report.results[0].points_earned == 15
    assert report.results[0].channel == "http"


async def test_lanerc_token_auth_error_case_insensitive() -> None:
    def http_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 400, "data": "", "msg": "Token已过期"})

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))

    cfg = ExternalServiceConfig(
        name="Lanerc",
        handler="lanerc",
        options={"baseurl": "https://api.example.test", "authorization": "expired"},
    )
    result = await LanercHandler(cfg, http, timeout=5).run()
    await http.aclose()

    assert result.status == CheckinStatus.FAILED
    assert result.error == "认证失败: Token已过期"


async def test_lanerc_clears_domain_cookies_between_accounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(lanerc_mod.asyncio, "sleep", fake_sleep)
    seen_cookies: list[tuple[str, str]] = []

    def http_handler(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(
            (request.headers.get("authorization", ""), request.headers.get("cookie", ""))
        )
        return httpx.Response(
            200,
            headers={"set-cookie": f"sid={request.headers.get('authorization', '')}; Path=/"},
            json={"code": 201, "data": "***", "msg": "Success"},
        )

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))

    cfg_a = ExternalServiceConfig(
        name="Lanerc-A",
        handler="lanerc",
        options={"baseurl": "https://api.example.test", "authorization": "tok-a", "max_times": 1},
    )
    cfg_b = ExternalServiceConfig(
        name="Lanerc-B",
        handler="lanerc",
        options={"baseurl": "https://api.example.test", "authorization": "tok-b", "max_times": 1},
    )

    res_a = await LanercHandler(cfg_a, http, timeout=5).run()
    res_b = await LanercHandler(cfg_b, http, timeout=5).run()
    await http.aclose()

    assert res_a.status == CheckinStatus.SUCCESS
    assert res_b.status == CheckinStatus.SUCCESS
    assert seen_cookies == [("tok-a", ""), ("tok-b", "")]
