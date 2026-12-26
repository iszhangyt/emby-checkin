"""新版 Nebula Emby（Nebula Media Mini App + 动作挑战人机验证）全链路单元测试。"""
import json
from typing import Any, Optional

import httpx
import pytest

from autosignin.core.config import TelegramServiceConfig
from autosignin.core.http_client import RetryAsyncClient
from autosignin.core.result import CheckinStatus
from autosignin.providers.captcha import (
    BalanceInfo,
    CaptchaBalanceError,
    CaptchaSolver,
    CaptchaTimeoutError,
    HCaptchaSolution,
    TurnstileSolution,
)
from autosignin.providers.nslsolver import NSLSolverClient
from autosignin.services.telegram.nebula import NebulaHandler, _format_local_datetime

from .conftest import FakeTelegramClient


class FakeCaptchaSolver(CaptchaSolver):
    """可控的 Mock 通用打码器，同时支持 Turnstile 与 hCaptcha"""

    provider_name = "mock-solver"
    supports_challenge = False

    def __init__(
        self,
        *,
        supports_hcaptcha: bool = True,
        hcaptcha_tokens: Optional[list[str]] = None,
        turnstile_tokens: Optional[list[str]] = None,
        raise_exc: Optional[Exception] = None,
    ):
        self.supports_hcaptcha = supports_hcaptcha
        self._hcaptcha_tokens = list(hcaptcha_tokens or ["P0_hcaptcha_tok"])
        self._turnstile_tokens = list(turnstile_tokens or ["0.turnstile_tok"])
        self._raise_exc = raise_exc
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def solve_turnstile(
        self,
        site_key: str,
        url: str,
        *,
        action: Optional[str] = None,
        cdata: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> TurnstileSolution:
        self.calls.append(
            ("turnstile", {"site_key": site_key, "url": url, "action": action, "cdata": cdata})
        )
        if self._raise_exc is not None:
            raise self._raise_exc
        tok = self._turnstile_tokens.pop(0)
        return TurnstileSolution(token=tok, user_agent="Mozilla/5.0 SolvedChrome/132")

    async def solve_hcaptcha(
        self,
        site_key: str,
        url: str,
        *,
        is_invisible: bool = False,
        enterprise_payload: Optional[dict[str, Any]] = None,
        user_agent: Optional[str] = None,
    ) -> HCaptchaSolution:
        self.calls.append(("hcaptcha", {"site_key": site_key, "url": url}))
        if self._raise_exc is not None:
            raise self._raise_exc
        tok = self._hcaptcha_tokens.pop(0)
        return HCaptchaSolution(token=tok)

    async def get_balance(self) -> BalanceInfo:
        return BalanceInfo(balance=10.0)


def _build_session_snapshot(
    *,
    checked_in_today: bool = False,
    enabled: bool = True,
    guarded: bool = True,
    balance: int = 440,
    reserved: int = 0,
    streak: int = 0,
    next_at: str = "2026-12-26T05:21:29Z",
    membership_override: Optional[dict[str, Any]] = None,
    playback_override: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """基于 2026-12-26 现网实测脱敏样本构造 /api/v1/telegram/app/session 响应"""
    membership: dict[str, Any] = {
        "checkin": {"guarded": guarded},
        "elsewhere": [],
        "expires_at": "2027-12-15T13:04:36Z",
        "keepalive": {
            "applies": False,
            "last": None,
            "min_watch_seconds": 0,
            "deadline": None,
            "state": "ok",
            "can_restore": False,
        },
        "kind": "free",
        "tier": "free",
        "renew_with": ["purchase", "code", "points"],
    }
    if membership_override:
        membership.update(membership_override)

    playback: dict[str, Any] = {"can_play": True, "code": "ok", "blocks": ""}
    if playback_override:
        playback.update(playback_override)

    return {
        "linked": True,
        "token": "emby-session-token-xyz",
        "expires_at": "2026-12-26T17:21:29.897763Z",
        "site": {"id": "***", "name": "***", "tier": "free"},
        "user": {"id": "***", "name": "***", "has_password": True},
        "home": {
            "checkin": {
                "enabled": enabled,
                "checked_in_today": checked_in_today,
                "streak": streak,
                "next_at": next_at,
                "award_min": 1,
                "award_max": 10,
            },
            "points": {"balance": balance, "reserved": reserved},
            "membership": membership,
            "playback": playback,
        },
    }


async def test_nebula_already_signed_zero_captcha_and_enrich_toggle() -> None:
    solver = FakeCaptchaSolver()
    snapshot = _build_session_snapshot(
        checked_in_today=True,
        balance=450,
        reserved=10,
        streak=5,
        next_at="2026-12-27T00:00:00Z",
    )

    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            body = json.loads(request.content.decode("utf-8"))
            assert body == {"init_data": "query_id=1&hash=ok"}
            return httpx.Response(200, json=snapshot)
        raise AssertionError(f"今日已签到时不应调用额外写接口: {request.url.path}")

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data="query_id=1&hash=ok")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    result = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "主账号",
        captcha_solver=solver,
        http_client=http,
        timeout=2,
    ).run()

    assert result.status == CheckinStatus.ALREADY_SIGNED
    assert result.total_points == 440  # balance(450) - reserved(10)
    assert result.points_unit == "积分"
    assert result.extra_info["连续签到"] == "5 天"
    assert result.extra_info["下次签到"] == _format_local_datetime("2026-12-27T00:00:00Z")
    assert result.extra_info["到期"] == _format_local_datetime("2027-12-15T13:04:36Z")
    assert solver.calls == []  # 零打码消耗

    # 关闭 enrich_info 仅保留连续签到与下次签到
    cfg_no_enrich = TelegramServiceConfig(
        name="Nebula",
        handler="nebula",
        bot_username="Nebula_Account_bot",
        options={"enrich_info": False},
    )
    res_plain = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg_no_enrich,
        "主账号",
        captcha_solver=solver,
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()
    assert res_plain.status == CheckinStatus.ALREADY_SIGNED
    assert "到期" not in res_plain.extra_info
    assert res_plain.extra_info["连续签到"] == "5 天"


async def test_nebula_guarded_hcaptcha_checkin_success_and_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slept: list[float] = []

    async def fake_sleep(sec: float) -> None:
        slept.append(sec)

    monkeypatch.setattr("autosignin.services.telegram.nebula.asyncio.sleep", fake_sleep)

    action_calls = 0
    submit_calls = 0

    def http_handler(request: httpx.Request) -> httpx.Response:
        nonlocal action_calls, submit_calls
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=True))
        assert request.headers["X-Emby-Token"] == "emby-session-token-xyz"
        if request.url.path == "/api/v1/actions":
            action_calls += 1
            body = json.loads(request.content.decode("utf-8"))
            assert body == {"action": "checkin", "ref": ""}
            return httpx.Response(
                200,
                json={
                    "challenge": {
                        "action": "checkin",
                        "cdata": f"nt-cdata-{action_calls}",
                        "provider": "hcaptcha",
                        "site_key": "c620e7ca-bf6a-4352-a918-b36c09426bb2",
                    },
                    "path": f"/api/v1/actions/act_{action_calls}",
                    "wait_ms": 3198,
                },
            )
        if request.url.path == "/api/v1/actions/act_1":
            submit_calls += 1
            assert json.loads(request.content.decode("utf-8")) == {"challenge": "P0_bad_tok"}
            return httpx.Response(403, json={"code": "challenge_failed", "error": "verification failed"})
        if request.url.path == "/api/v1/actions/act_2":
            submit_calls += 1
            assert json.loads(request.content.decode("utf-8")) == {"challenge": "P0_good_tok"}
            return httpx.Response(
                200,
                json={
                    "awarded": 7,
                    "balance": 447,
                    "streak": 1,
                    "next_at": "2026-12-27T00:00:00Z",
                },
            )
        return httpx.Response(404)

    solver = FakeCaptchaSolver(hcaptcha_tokens=["P0_bad_tok", "P0_good_tok"])
    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data="query_id=2&hash=ok")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    result = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "主账号",
        captcha_solver=solver,
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 7
    assert result.total_points == 447
    assert result.points_unit == "积分"
    assert result.extra_info["连续签到"] == "1 天"
    assert result.extra_info["下次签到"] == _format_local_datetime("2026-12-27T00:00:00Z")
    assert action_calls == 2
    assert submit_calls == 2
    assert len(solver.calls) == 2
    assert solver.calls[0][0] == "hcaptcha"
    assert any(abs(s - 3.198) < 1e-6 for s in slept)


async def test_nebula_guarded_turnstile_and_null_challenge_and_503_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr("autosignin.services.telegram.nebula.asyncio.sleep", fast_sleep)

    # 1. Turnstile 挑战 + 503 Retry-After 短退避后成功，并透传 action/cdata 且同步 UA
    action_hits = 0
    submit_hits = 0

    def http_turnstile(request: httpx.Request) -> httpx.Response:
        nonlocal action_hits, submit_hits
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=True))
        if request.url.path == "/api/v1/actions":
            action_hits += 1
            if action_hits == 1:
                return httpx.Response(503, headers={"Retry-After": "2"}, json={"code": "try_again"})
            return httpx.Response(
                200,
                json={
                    "challenge": {
                        "provider": "turnstile",
                        "site_key": "0x4AAAAA_NEBULA",
                        "action": "checkin",
                        "cdata": "cf-cdata-99",
                    },
                    "path": "/api/v1/actions/ts_ok",
                    "wait_ms": 1200,
                },
            )
        if request.url.path == "/api/v1/actions/ts_ok":
            submit_hits += 1
            assert request.headers["User-Agent"] == "Mozilla/5.0 SolvedChrome/132"
            assert json.loads(request.content.decode("utf-8")) == {"challenge": "0.ts_tok_1"}
            if submit_hits == 1:
                return httpx.Response(503, headers={"Retry-After": "1"})
            return httpx.Response(200, json={"awarded": 4, "balance": 444, "streak": 2, "next_at": "2026-12-27T00:00:00Z"})
        return httpx.Response(404)

    solver = FakeCaptchaSolver(turnstile_tokens=["0.ts_tok_1"])
    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_turnstile))
    tg = FakeTelegramClient(web_app_init_data="query_id=3")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    res_ts = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "主账号",
        captcha_solver=solver,
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()

    assert res_ts.status == CheckinStatus.SUCCESS
    assert res_ts.points_earned == 4
    assert res_ts.total_points == 444
    assert solver.calls == [
        (
            "turnstile",
            {
                "site_key": "0x4AAAAA_NEBULA",
                "url": "https://emby.nebula-media.org/tg",
                "action": "checkin",
                "cdata": "cf-cdata-99",
            },
        )
    ]

    # 2. challenge 为 null 时不调用任何打码商，直接提交空串成功
    def http_null_ch(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=True))
        if request.url.path == "/api/v1/actions":
            return httpx.Response(200, json={"challenge": None, "path": "/api/v1/actions/free_act", "wait_ms": 500})
        if request.url.path == "/api/v1/actions/free_act":
            assert json.loads(request.content.decode("utf-8")) == {"challenge": ""}
            return httpx.Response(200, json={"awarded": 3, "balance": 443, "streak": 1, "next_at": "2026-12-27T00:00:00Z"})
        return httpx.Response(404)

    http_null = RetryAsyncClient(timeout=5, max_retries=0)
    http_null._client = httpx.AsyncClient(transport=httpx.MockTransport(http_null_ch))
    res_null = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "主账号",
        captcha_solver=None,
        http_client=http_null,
        timeout=2,
    ).run()
    await http_null.aclose()

    assert res_null.status == CheckinStatus.SUCCESS
    assert res_null.points_earned == 3
    assert res_null.total_points == 443


async def test_nebula_direct_checkin_fallback_to_action_and_points_enrich(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr("autosignin.services.telegram.nebula.asyncio.sleep", fast_sleep)

    tg = FakeTelegramClient(web_app_init_data="query_id=4")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    # 1. guarded=False 直签成功，但返回体缺少 balance -> 容错补查 GET /api/v1/points
    def http_direct(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=False))
        if request.url.path == "/api/v1/points/checkin" and request.method == "POST":
            return httpx.Response(200, json={"awarded": 6, "streak": 3, "next_at": "2026-12-27T00:00:00Z"})
        if request.url.path == "/api/v1/points":
            return httpx.Response(200, json={"balance": 500, "reserved": 20})
        return httpx.Response(404)

    http1 = RetryAsyncClient(timeout=5, max_retries=0)
    http1._client = httpx.AsyncClient(transport=httpx.MockTransport(http_direct))
    res1 = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http1, timeout=2
    ).run()
    await http1.aclose()
    assert res1.status == CheckinStatus.SUCCESS
    assert res1.points_earned == 6
    assert res1.total_points == 480

    # 2. 直签成功但补查 /api/v1/points 失败 -> 静默降级保持 SUCCESS
    def http_direct_pts_fail(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=False))
        if request.url.path == "/api/v1/points/checkin" and request.method == "POST":
            return httpx.Response(200, json={"awarded": 2, "streak": 1})
        if request.url.path == "/api/v1/points":
            return httpx.Response(502)
        return httpx.Response(404)

    http2 = RetryAsyncClient(timeout=5, max_retries=0)
    http2._client = httpx.AsyncClient(transport=httpx.MockTransport(http_direct_pts_fail))
    res2 = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http2, timeout=2
    ).run()
    await http2.aclose()
    assert res2.status == CheckinStatus.SUCCESS
    assert res2.points_earned == 2
    assert res2.total_points is None

    # 3. guarded=False 直签返回 action_required -> 自动转入 /api/v1/actions 签通
    def http_action_required(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=False))
        if request.url.path == "/api/v1/points/checkin" and request.method == "POST":
            return httpx.Response(403, json={"code": "action_required"})
        if request.url.path == "/api/v1/actions":
            return httpx.Response(200, json={"challenge": None, "path": "/api/v1/actions/fb_1", "wait_ms": 100})
        if request.url.path == "/api/v1/actions/fb_1":
            return httpx.Response(200, json={"awarded": 5, "balance": 445, "streak": 1})
        return httpx.Response(404)

    http3 = RetryAsyncClient(timeout=5, max_retries=0)
    http3._client = httpx.AsyncClient(transport=httpx.MockTransport(http_action_required))
    res3 = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http3, timeout=2
    ).run()
    await http3.aclose()
    assert res3.status == CheckinStatus.SUCCESS
    assert res3.points_earned == 5
    assert res3.total_points == 445


async def test_nebula_captcha_errors_and_unsupported_provider() -> None:
    tg = FakeTelegramClient(web_app_init_data="query_id=5")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    def http_hcaptcha(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=True))
        if request.url.path == "/api/v1/actions":
            return httpx.Response(
                200,
                json={
                    "challenge": {
                        "provider": "hcaptcha",
                        "site_key": "c620e7ca-bf6a-4352-a918-b36c09426bb2",
                        "action": "checkin",
                        "cdata": "x",
                    },
                    "path": "/api/v1/actions/hc_1",
                    "wait_ms": 0,
                },
            )
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_hcaptcha))

    # 1. 未配置打码服务 -> FAILED 且明确提示
    res_none = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", captcha_solver=None, http_client=http, timeout=2
    ).run()
    assert res_none.status == CheckinStatus.FAILED
    assert "hcaptcha" in (res_none.error or "").lower()

    # 2. 使用不支持 hCaptcha 的 NSLSolver -> FAILED 且提示更换打码商
    nsl = NSLSolverClient("nsl-key", http_client=http)
    res_nsl = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", captcha_solver=nsl, http_client=http, timeout=2
    ).run()
    assert res_nsl.status == CheckinStatus.FAILED
    assert "不支持 hCaptcha" in (res_nsl.error or "")

    # 3. 打码商余额不足 -> ERROR；打码超时 -> TIMEOUT
    res_bal = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "主账号",
        captcha_solver=FakeCaptchaSolver(raise_exc=CaptchaBalanceError("zero balance")),
        http_client=http,
        timeout=2,
    ).run()
    assert res_bal.status == CheckinStatus.ERROR
    assert "余额不足" in (res_bal.error or "")

    res_to = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "主账号",
        captcha_solver=FakeCaptchaSolver(raise_exc=CaptchaTimeoutError("solve timeout")),
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()
    assert res_to.status == CheckinStatus.TIMEOUT


async def test_nebula_edge_cases_recheck_redaction_and_status_variants() -> None:
    tg = FakeTelegramClient(web_app_init_data="query_id=6")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    # 1. checkin.enabled=false 零打码直接返回 FAILED
    def http_disabled(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_build_session_snapshot(enabled=False))

    http_d = RetryAsyncClient(timeout=5, max_retries=0)
    http_d._client = httpx.AsyncClient(transport=httpx.MockTransport(http_disabled))
    res_d = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_d, timeout=2
    ).run()
    await http_d.aclose()
    assert res_d.status == CheckinStatus.FAILED
    assert "暂未开放签到" in (res_d.error or "")

    # 2. linked=false 未绑定账号 -> FAILED
    http_unlinked = RetryAsyncClient(timeout=5, max_retries=0)
    http_unlinked._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"linked": False}))
    )
    res_unlinked = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_unlinked, timeout=2
    ).run()
    await http_unlinked.aclose()
    assert res_unlinked.status == CheckinStatus.FAILED
    assert "尚未绑定" in (res_unlinked.message or "")

    # 3. 未知响应（缺 awarded）绝不假成功且递归脱敏敏感字段
    def http_unknown_sensitive(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=False))
        return httpx.Response(
            200,
            json={"token": "LEAK_TOK", "last_ip": "1.2.3.4", "password": "SECRET", "weird": True},
        )

    http_u = RetryAsyncClient(timeout=5, max_retries=0)
    http_u._client = httpx.AsyncClient(transport=httpx.MockTransport(http_unknown_sensitive))
    res_u = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_u, timeout=2
    ).run()
    await http_u.aclose()
    assert res_u.status == CheckinStatus.UNKNOWN
    assert "LEAK_TOK" not in res_u.message
    assert "1.2.3.4" not in res_u.message
    assert "SECRET" not in res_u.message

    # 4. 提交遇 500 但二次核验 /api/v1/points/checkin 确认今天已签到 -> 转 ALREADY_SIGNED
    def http_500_then_already(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=False))
        if request.url.path == "/api/v1/points/checkin" and request.method == "POST":
            return httpx.Response(500, json={"code": "try_again"})
        if request.url.path == "/api/v1/points/checkin" and request.method == "GET":
            return httpx.Response(
                200,
                json={"enabled": True, "checked_in_today": True, "streak": 2, "next_at": "2026-12-27T00:00:00Z"},
            )
        if request.url.path == "/api/v1/points":
            return httpx.Response(200, json={"balance": 445, "reserved": 0})
        return httpx.Response(404)

    http_rc = RetryAsyncClient(timeout=5, max_retries=0)
    http_rc._client = httpx.AsyncClient(transport=httpx.MockTransport(http_500_then_already))
    res_rc = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_rc, timeout=2
    ).run()
    await http_rc.aclose()
    assert res_rc.status == CheckinStatus.ALREADY_SIGNED
    assert res_rc.total_points == 445
    assert res_rc.extra_info["连续签到"] == "2 天"

    # 5. keepalive 预警 + 播放受限 + whitelist 永久有效 + options.api_base 覆盖
    warn_snapshot = _build_session_snapshot(
        checked_in_today=True,
        membership_override={
            "kind": "paid",
            "expires_at": "2027-06-01T00:00:00Z",
            "keepalive": {
                "applies": True,
                "state": "warning",
                "deadline": "2027-01-10T00:00:00Z",
                "can_restore": False,
            },
        },
        playback_override={"can_play": False, "code": "suspended"},
    )
    http_w = RetryAsyncClient(timeout=5, max_retries=0)
    http_w._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=warn_snapshot))
    )
    cfg_custom = TelegramServiceConfig(
        name="Nebula",
        handler="nebula",
        bot_username="Nebula_Account_bot",
        options={"api_base": "https://mirror.nebula-media.org/api/v1/"},
    )
    h_custom = NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg_custom, "主账号", http_client=http_w, timeout=2
    )
    assert h_custom.api_base == "https://mirror.nebula-media.org"
    assert h_custom.web_app_url == "https://mirror.nebula-media.org/tg"
    res_w = await h_custom.run()
    await http_w.aclose()
    assert res_w.status == CheckinStatus.ALREADY_SIGNED
    assert "即将过期" in res_w.extra_info["保号"]
    assert res_w.extra_info["状态"] == "播放受限(suspended)"

    # 6. 非法 action path 返回 UNKNOWN；initData 缺失返回 ERROR
    def http_bad_path(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=True))
        if request.url.path == "/api/v1/actions":
            return httpx.Response(200, json={"path": "/evil/redirect", "wait_ms": 0, "challenge": None})
        return httpx.Response(404)

    http_bp = RetryAsyncClient(timeout=5, max_retries=0)
    http_bp._client = httpx.AsyncClient(transport=httpx.MockTransport(http_bad_path))
    res_bp = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_bp, timeout=2
    ).run()
    await http_bp.aclose()
    assert res_bp.status == CheckinStatus.UNKNOWN

    tg_empty = FakeTelegramClient(web_app_init_data=None)
    res_err = await NebulaHandler(
        tg_empty.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", timeout=2
    ).run()
    assert res_err.status == CheckinStatus.ERROR


async def test_nebula_review_regressions_context_retry_and_url_cleanup() -> None:
    from autosignin.services.telegram.nebula import _parse_retry_after

    # 1. _parse_retry_after 过滤 inf/nan 与负数，防止 int() 溢出
    assert _parse_retry_after("inf") is None
    assert _parse_retry_after("NaN") is None
    assert _parse_retry_after("-3") is None
    assert _parse_retry_after("4.5") == 4.5

    # 2. _clean_web_app_url 同时剥离 ?query 与 #fragment
    tg = FakeTelegramClient(web_app_init_data="query_id=7")
    cfg_qs = TelegramServiceConfig(
        name="Nebula",
        handler="nebula",
        bot_username="Nebula_Account_bot",
        options={"web_app_url": "https://emby.nebula-media.org/tg?go=checkin#home"},
    )
    h_qs = NebulaHandler(tg.open_bot_session("Nebula_Account_bot", 2), cfg_qs, "主账号", timeout=2)
    assert h_qs._clean_web_app_url() == "https://emby.nebula-media.org/tg"

    # 3. /api/v1/actions 返回 already_checked_in 时完整保留 home 中的余额、到期与播放状态上下文
    def http_action_already(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=True, balance=440))
        if request.url.path == "/api/v1/actions":
            return httpx.Response(409, json={"code": "already_checked_in"})
        if request.url.path == "/api/v1/points/checkin":
            return httpx.Response(200, json={"enabled": True, "checked_in_today": True, "streak": 4, "next_at": "2026-12-27T00:00:00Z"})
        if request.url.path == "/api/v1/points":
            return httpx.Response(502)  # 故意让余额补查失败，验证回退保留 home 余额 440
        return httpx.Response(404)

    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")
    http_aa = RetryAsyncClient(timeout=5, max_retries=0)
    http_aa._client = httpx.AsyncClient(transport=httpx.MockTransport(http_action_already))
    res_aa = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_aa, timeout=2
    ).run()
    await http_aa.aclose()
    assert res_aa.status == CheckinStatus.ALREADY_SIGNED
    assert res_aa.total_points == 440
    assert res_aa.extra_info["连续签到"] == "4 天"
    assert res_aa.extra_info["到期"] == _format_local_datetime("2027-12-15T13:04:36Z")

    # 4. 签到写接口遇到 ReadTimeout 时绝不触发 RetryAsyncClient 重试（max_retries=2 下仅发 1 次 POST）
    post_hits = 0

    def http_write_timeout(request: httpx.Request) -> httpx.Response:
        nonlocal post_hits
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=False))
        if request.url.path == "/api/v1/points/checkin" and request.method == "POST":
            post_hits += 1
            raise httpx.ReadTimeout("write timed out", request=request)
        return httpx.Response(404)

    http_wt = RetryAsyncClient(timeout=5, max_retries=2, backoff_base=0.01)
    http_wt._client = httpx.AsyncClient(transport=httpx.MockTransport(http_write_timeout))
    res_wt = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_wt, timeout=2
    ).run()
    await http_wt.aclose()
    assert res_wt.status == CheckinStatus.TIMEOUT
    assert post_hits == 1

    # 5. 签到成功返回负 balance 时自动补查 /api/v1/points，不透出负数余额
    def http_neg_balance(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/telegram/app/session":
            return httpx.Response(200, json=_build_session_snapshot(checked_in_today=False, guarded=False))
        if request.url.path == "/api/v1/points/checkin" and request.method == "POST":
            return httpx.Response(200, json={"awarded": 3, "balance": -1, "streak": 1})
        if request.url.path == "/api/v1/points":
            return httpx.Response(200, json={"balance": 443, "reserved": 0})
        return httpx.Response(404)

    http_nb = RetryAsyncClient(timeout=5, max_retries=0)
    http_nb._client = httpx.AsyncClient(transport=httpx.MockTransport(http_neg_balance))
    res_nb = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_nb, timeout=2
    ).run()
    await http_nb.aclose()
    assert res_nb.status == CheckinStatus.SUCCESS
    assert res_nb.points_earned == 3
    assert res_nb.total_points == 443
