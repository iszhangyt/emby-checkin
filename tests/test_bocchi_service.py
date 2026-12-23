"""結束バンド（Bocchi）Emby 签到服务单元测试（集成 NSLSolver API）。"""
import base64
import json
from urllib.parse import quote

import httpx

from autosignin.core.config import CaptchaSolverConfig, NSLSolverConfig, TelegramServiceConfig
from autosignin.core.http_client import RetryAsyncClient
from autosignin.core.registry import discover_plugins, get_service_handler
from autosignin.core.result import CheckinReport, CheckinStatus
from autosignin.notifiers.telegram import render_telegram_html
from autosignin.providers.captcha import create_captcha_solver
from autosignin.providers.nslsolver import create_nslsolver_client
from autosignin.services.telegram.bocchi import BocchiHandler, _format_local_datetime
from tests.conftest import FakeTelegramClient, FakeVisionRecognizer

SAMPLE_INIT_DATA = (
    f"query_id=AAH123&user={quote(json.dumps({'id': 100001, 'first_name': 'demo'}))}&auth_date=1797249700&hash=abc"
)

SAMPLE_AUTH_RESPONSE = {
    "success": True,
    "user": {
        "id": 3059,
        "userName": "secret_user",
        "email": "secret@example.com",
        "rCoin": 257.2,
        "telegramId": "100001",
        "level": 1,
        "membership": {
            "level": 1,
            "name": "会员",
            "privileges": {"featureCheckIn": True},
        },
    },
    "token": "secret_jwt_token",
}

SAMPLE_EMBY_ACCOUNTS = {
    "success": True,
    "accounts": [
        {
            "id": "acc_1",
            "name": "PiliPili X 結束バンド",
            "url": "https://secret-line.example.com",
            "isActive": True,
            "activateTo": "2027-01-08T16:06:21.960Z",
            "embyId": "secret_emby_id",
            "status": "normal",
        }
    ],
}

SAMPLE_VERIFICATION_TURNSTILE = {
    "checkin": {
        "type": "cloudflare_turnstile_v2",
        "enabled": True,
        "siteKey": "0x4AAAAAAB5_0tUcL7Homqv5",
    }
}

SAMPLE_VERIFICATION_NONE = {
    "checkin": {
        "type": "none",
        "enabled": False,
    }
}

FAKE_PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
).decode("ascii")


def test_bocchi_handler_registered() -> None:
    discover_plugins(force=True)
    cls = get_service_handler("bocchi", expected_channel="telegram")
    assert cls is BocchiHandler


async def test_bocchi_already_signed_direct_without_nslsolver_and_renders_decimal_html() -> None:
    nsl_called = False

    def http_handler(request: httpx.Request) -> httpx.Response:
        nonlocal nsl_called
        if request.url.host == "api.nslsolver.com":
            nsl_called = True
            return httpx.Response(500)
        assert "Mozilla/5.0" in request.headers.get("User-Agent", "")
        path = request.url.path
        if path == "/api/telegram-miniapp/checkin/status":
            assert request.headers.get("X-Telegram-Init-Data") == SAMPLE_INIT_DATA
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "hasCheckedInToday": True,
                    "amount": 4.27,
                    "currencyUnit": "STARRY",
                    "checkInTime": "2026-12-14T12:32:55.934Z",
                },
            )
        if path == "/api/telegram-miniapp/auth":
            body = json.loads(request.content.decode("utf-8"))
            assert body["telegramId"] == "100001"
            return httpx.Response(200, json=SAMPLE_AUTH_RESPONSE)
        if path == "/api/telegram-miniapp/emby-accounts":
            return httpx.Response(200, json=SAMPLE_EMBY_ACCOUNTS)
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data=SAMPLE_INIT_DATA)
    cfg = TelegramServiceConfig(
        name="結束バンド Emby",
        handler="bocchi",
        bot_username="Bocchi_the_Roc_bot",
        options={"nslsolver": "test-nsl-key"},
    )

    result = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg, "moko", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert not nsl_called  # 今日已签到零调用 NSLSolver、零扣费
    assert result.status == CheckinStatus.ALREADY_SIGNED
    assert result.total_points == 257.2
    assert result.points_unit == "STARRY"
    assert result.extra_info["会员等级"] == "会员 (Lv.1)"
    assert result.extra_info["到期"] == _format_local_datetime("2027-01-08T16:06:21.960Z")
    assert result.extra_info["今日已获"] == "+4.27 STARRY"
    assert result.extra_info["签到时间"] == _format_local_datetime("2026-12-14T12:32:55.934Z")
    assert tg.web_app_requests == [("https://mambo-hachimi.biliblili.uk/telegram-miniapp", False)]
    assert tg.marked_read_chats == []

    report = CheckinReport()
    report.add_result(result)
    report.finalize()
    html_text = render_telegram_html(report)
    assert "当前 <code>257.2</code> STARRY" in html_text
    assert "secret_user" not in html_text
    assert "secret_jwt_token" not in html_text


async def test_bocchi_turnstile_solved_by_injected_nslsolver() -> None:
    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.nslsolver.com":
            assert request.url.path == "/solve"
            assert request.headers["X-API-Key"] == "global-nsl-key"
            body = json.loads(request.content.decode("utf-8"))
            assert body == {
                "type": "turnstile",
                "site_key": "0x4AAAAAAB5_0tUcL7Homqv5",
                "url": "https://mambo-hachimi.biliblili.uk/telegram-miniapp",
            }
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "type": "turnstile",
                    "token": "0.NSL_solved_token_999",
                    "cost": 0.0008,
                    "solve_time_ms": 230,
                },
            )

        path = request.url.path
        if path == "/api/telegram-miniapp/checkin/status":
            return httpx.Response(
                200,
                json={"success": True, "hasCheckedInToday": False, "amount": 0, "currencyUnit": "STARRY"},
            )
        if path == "/api/settings/site/public":
            return httpx.Response(200, json={"signInEnabled": "true", "currencyUnit": "STARRY"})
        if path == "/api/settings/verification/public":
            return httpx.Response(200, json=SAMPLE_VERIFICATION_TURNSTILE)
        if path == "/api/telegram-miniapp/checkin":
            assert json.loads(request.content.decode("utf-8")) == {
                "verificationToken": "0.NSL_solved_token_999"
            }
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "message": "签到成功",
                    "amount": 4.27,
                    "currencyUnit": "STARRY",
                    "balance": 257.2,
                    "hasCheckedIn": True,
                },
            )
        if path == "/api/telegram-miniapp/auth":
            return httpx.Response(200, json=SAMPLE_AUTH_RESPONSE)
        if path == "/api/telegram-miniapp/emby-accounts":
            return httpx.Response(200, json=SAMPLE_EMBY_ACCOUNTS)
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data=SAMPLE_INIT_DATA)
    cfg = TelegramServiceConfig(
        name="結束バンド Emby",
        handler="bocchi",
        bot_username="Bocchi_the_Roc_bot",
    )
    nslsolver = create_nslsolver_client(
        NSLSolverConfig(api_key="global-nsl-key", max_retries=0),
        http_client=http,
    )

    result = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2),
        cfg,
        "moko",
        nslsolver=nslsolver,
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 4.27
    assert result.total_points == 257.2
    assert result.extra_info["会员等级"] == "会员 (Lv.1)"


async def test_bocchi_nslsolver_challenge_fallback_with_proxy_and_duplicate_checkin() -> None:
    status_calls = 0

    def http_handler(request: httpx.Request) -> httpx.Response:
        nonlocal status_calls
        if request.url.host == "api.nslsolver.com":
            body = json.loads(request.content.decode("utf-8"))
            assert "#" not in body["url"]
            if body["type"] == "challenge":
                assert body["proxy"] == "http://u:p@1.2.3.4:8080"
                return httpx.Response(
                    200,
                    json={
                        "type": "challenge",
                        "cookies": {"cf_clearance": "cf_nsl_999"},
                        "user_agent": "Mozilla/5.0 NSLChrome/132",
                        "cost": 0.001,
                    },
                )
            return httpx.Response(200, json={"type": "turnstile", "token": "0.tok_dup"})

        assert "#" not in request.headers.get("Referer", "")
        path = request.url.path
        if path == "/api/telegram-miniapp/checkin/status":
            status_calls += 1
            if status_calls == 1:
                return httpx.Response(
                    503,
                    headers={"content-type": "text/html", "cf-mitigated": "challenge"},
                    text="<html><title>Just a moment...</title></html>",
                )
            assert request.headers.get("Cookie") == "cf_clearance=cf_nsl_999"
            assert request.headers.get("User-Agent") == "Mozilla/5.0 NSLChrome/132"
            return httpx.Response(200, json={"success": True, "hasCheckedInToday": False, "amount": 0})
        if path == "/api/settings/site/public":
            return httpx.Response(200, json={"signInEnabled": "true"})
        if path == "/api/settings/verification/public":
            return httpx.Response(200, json=SAMPLE_VERIFICATION_TURNSTILE)
        if path == "/api/telegram-miniapp/checkin":
            return httpx.Response(
                400,
                json={
                    "success": False,
                    "message": "今日已签到，请明天再来",
                    "hasCheckedIn": True,
                    "amount": 4.27,
                    "currencyUnit": "STARRY",
                    "balance": 257.2,
                },
            )
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=2, backoff_base=0.01)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data=SAMPLE_INIT_DATA)
    cfg = TelegramServiceConfig(
        name="結束バンド Emby",
        handler="bocchi",
        bot_username="Bocchi_the_Roc_bot",
        options={
            "web_app_url": "https://mambo-hachimi.biliblili.uk/telegram-miniapp#checkin",
            "enrich_info": False,
            "nslsolver": {
                "api_key": "local-key",
                "proxy": "http://u:p@1.2.3.4:8080",
                "max_retries": 0,
            },
        },
    )

    handler = BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg, "moko", http_client=http, timeout=2
    )
    used_proxy_urls: list[str] = []
    proxy_hits = 0

    def fake_create_proxy_client(proxy_url: str) -> httpx.AsyncClient:
        used_proxy_urls.append(proxy_url)

        def proxy_transport(req: httpx.Request) -> httpx.Response:
            nonlocal proxy_hits
            proxy_hits += 1
            return http_handler(req)

        return httpx.AsyncClient(transport=httpx.MockTransport(proxy_transport))

    handler._create_proxy_client = fake_create_proxy_client  # type: ignore[method-assign]
    res = await handler.run()
    await http.aclose()

    assert res.status == CheckinStatus.ALREADY_SIGNED
    assert res.total_points == 257.2
    assert res.extra_info["今日已获"] == "+4.27 STARRY"
    assert status_calls == 2  # 503 CF 盾立刻切 challenge，绝不空撞 3 次
    assert used_proxy_urls == ["http://u:p@1.2.3.4:8080"]
    assert proxy_hits >= 4  # 过盾后的 status/site/verification/checkin 均经由同代理客户端发送
    assert handler._proxy_client is None  # 结束时已安全关闭释放


async def test_bocchi_nslsolver_errors_and_missing_key() -> None:
    tg = FakeTelegramClient(web_app_init_data=SAMPLE_INIT_DATA)

    def make_base_handler(nsl_resp: httpx.Response):
        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.nslsolver.com":
                return nsl_resp
            path = request.url.path
            if path == "/api/telegram-miniapp/checkin/status":
                return httpx.Response(200, json={"success": True, "hasCheckedInToday": False, "amount": 0})
            if path == "/api/settings/site/public":
                return httpx.Response(200, json={"signInEnabled": "true"})
            if path == "/api/settings/verification/public":
                return httpx.Response(200, json=SAMPLE_VERIFICATION_TURNSTILE)
            return httpx.Response(404)

        return _handler

    # 1. 未配置 API Key -> 明确 FAILED
    http_no = RetryAsyncClient(timeout=5, max_retries=0)
    http_no._client = httpx.AsyncClient(transport=httpx.MockTransport(make_base_handler(httpx.Response(500))))
    res_no = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2),
        TelegramServiceConfig(name="結束バンド Emby", handler="bocchi", bot_username="Bocchi_the_Roc_bot"),
        "moko",
        http_client=http_no,
        timeout=2,
    ).run()
    await http_no.aclose()
    assert res_no.status == CheckinStatus.FAILED
    assert "captcha" in (res_no.error or "")

    # 2. 401/402/403 -> ERROR；429/400 -> FAILED
    cfg_nsl = TelegramServiceConfig(
        name="結束バンド Emby",
        handler="bocchi",
        bot_username="Bocchi_the_Roc_bot",
        options={"nslsolver": {"api_key": "k", "max_retries": 0}},
    )
    for code, expected_status in (
        (401, CheckinStatus.ERROR),
        (402, CheckinStatus.ERROR),
        (403, CheckinStatus.ERROR),
        (429, CheckinStatus.FAILED),
        (400, CheckinStatus.FAILED),
    ):
        http_c = RetryAsyncClient(timeout=5, max_retries=0)
        http_c._client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                make_base_handler(httpx.Response(code, json={"error": f"nsl-{code}"}))
            )
        )
        res = await BocchiHandler(
            tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg_nsl, "moko", http_client=http_c, timeout=2
        ).run()
        await http_c.aclose()
        assert res.status == expected_status
        assert f"nsl-{code}" in (res.error or "")


async def test_bocchi_cookie_isolation_custom_captcha_and_edge_cases() -> None:
    tg = FakeTelegramClient(web_app_init_data=SAMPLE_INIT_DATA)

    # 1. 多账号复用同一 RetryAsyncClient 隔离 server_name_session Cookie
    seen_cookies: list[str] = []

    def http_multi_account(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(request.headers.get("Cookie", ""))
        if request.url.path == "/api/telegram-miniapp/checkin/status":
            return httpx.Response(
                200,
                headers={"Set-Cookie": f"server_name_session=sess_{len(seen_cookies)}; Path=/; HttpOnly"},
                json={"success": True, "hasCheckedInToday": True, "amount": 1.0, "currencyUnit": "STARRY"},
            )
        return httpx.Response(200, json=SAMPLE_AUTH_RESPONSE)

    shared_http = RetryAsyncClient(timeout=5, max_retries=0)
    shared_http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_multi_account))
    cfg_plain = TelegramServiceConfig(
        name="結束バンド Emby",
        handler="bocchi",
        bot_username="Bocchi_the_Roc_bot",
        options={"enrich_info": False},
    )
    await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg_plain, "accA", http_client=shared_http, timeout=2
    ).run()
    seen_cookies.clear()
    await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg_plain, "accB", http_client=shared_http, timeout=2
    ).run()
    await shared_http.aclose()
    assert seen_cookies[0] == ""

    # 2. custom_captcha 复用框架 AI 视觉识别 + 非法 max_captcha_retries 回退默认值
    def http_captcha(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/telegram-miniapp/checkin/status":
            return httpx.Response(200, json={"success": True, "hasCheckedInToday": False, "amount": 0})
        if path == "/api/settings/site/public":
            return httpx.Response(200, json={"signInEnabled": "true"})
        if path == "/api/settings/verification/public":
            return httpx.Response(200, json={"checkin": {"type": "custom_captcha", "enabled": True}})
        if path == "/api/captcha/generate":
            return httpx.Response(
                200,
                json={"success": True, "data": {"sessionId": "cap_1", "imageData": FAKE_PNG_DATA_URL}},
            )
        if path == "/api/captcha/verify":
            assert json.loads(request.content.decode("utf-8")) == {
                "action": "checkin",
                "answer": "AB12",
                "sessionId": "cap_1",
            }
            return httpx.Response(200, json={"success": True})
        if path == "/api/telegram-miniapp/checkin":
            assert json.loads(request.content.decode("utf-8")) == {"verificationToken": "cap_1"}
            return httpx.Response(200, json={"success": True, "amount": 1.5, "balance": 100.5})
        return httpx.Response(404)

    http_cap = RetryAsyncClient(timeout=5, max_retries=0)
    http_cap._client = httpx.AsyncClient(transport=httpx.MockTransport(http_captcha))
    res_cap = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2),
        TelegramServiceConfig(
            name="結束バンド Emby",
            handler="bocchi",
            bot_username="Bocchi_the_Roc_bot",
            options={"enrich_info": False, "max_captcha_retries": "bad"},
        ),
        "moko",
        vision=FakeVisionRecognizer(["AB12"]),
        http_client=http_cap,
        timeout=2,
    ).run()
    await http_cap.aclose()
    assert res_cap.status == CheckinStatus.SUCCESS
    assert res_cap.points_earned == 1.5
    assert res_cap.total_points == 100.5

    # 3. 未知响应缺 amount -> UNKNOWN 且敏感字段脱敏；503 CF 盾且 challenge 失败时不额外重复撞 503
    hits_503 = 0

    def http_503_fail(request: httpx.Request) -> httpx.Response:
        nonlocal hits_503
        if request.url.host == "api.nslsolver.com":
            return httpx.Response(400, json={"error": "challenge failed"})
        hits_503 += 1
        return httpx.Response(
            503,
            headers={"content-type": "text/html", "cf-mitigated": "challenge"},
            text="<html><title>Just a moment...</title></html>",
        )

    http_cf_fail = RetryAsyncClient(timeout=5, max_retries=2, backoff_base=0.01)
    http_cf_fail._client = httpx.AsyncClient(transport=httpx.MockTransport(http_503_fail))
    res_cf_fail = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2),
        TelegramServiceConfig(
            name="結束バンド Emby",
            handler="bocchi",
            bot_username="Bocchi_the_Roc_bot",
            options={"nslsolver": {"api_key": "k", "proxy": "http://1.2.3.4:8080", "max_retries": 0}},
        ),
        "moko",
        http_client=http_cf_fail,
        timeout=2,
    ).run()
    await http_cf_fail.aclose()
    assert res_cf_fail.status == CheckinStatus.ERROR
    assert hits_503 == 1  # challenge 失败时不落入普通 503 重试循环

    def http_unknown(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/telegram-miniapp/checkin/status":
            return httpx.Response(200, json={"success": True, "hasCheckedInToday": False, "amount": 0})
        if path == "/api/settings/site/public":
            return httpx.Response(200, json={"signInEnabled": "true"})
        if path == "/api/settings/verification/public":
            return httpx.Response(200, json=SAMPLE_VERIFICATION_NONE)
        if path == "/api/telegram-miniapp/checkin":
            return httpx.Response(200, json={"success": True, "token": "SECRET_TOK", "api_key": "SECRET_KEY"})
        return httpx.Response(404)

    http_u = RetryAsyncClient(timeout=5, max_retries=0)
    http_u._client = httpx.AsyncClient(transport=httpx.MockTransport(http_unknown))
    res_u = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg_plain, "moko", http_client=http_u, timeout=2
    ).run()
    await http_u.aclose()
    assert res_u.status == CheckinStatus.UNKNOWN
    assert "SECRET_TOK" not in res_u.message
    assert "SECRET_KEY" not in res_u.message


async def test_bocchi_turnstile_solved_by_2captcha_syncs_user_agent() -> None:
    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.2captcha.com":
            body = json.loads(request.content.decode("utf-8"))
            assert body["clientKey"] == "2cap-live-key"
            if request.url.path == "/createTask":
                assert body["task"]["type"] == "TurnstileTaskProxyless"
                assert body["task"]["websiteKey"] == "0x4AAAAAAB5_0tUcL7Homqv5"
                assert "userAgent" not in body["task"]  # Standalone Turnstile 不强传旧版 UA
                return httpx.Response(200, json={"errorId": 0, "taskId": 4242})
            if request.url.path == "/getTaskResult":
                return httpx.Response(
                    200,
                    json={
                        "errorId": 0,
                        "status": "ready",
                        "solution": {
                            "token": "0.2cap_bocchi_token",
                            "userAgent": "Mozilla/5.0 TwoCaptchaUA/132",
                        },
                        "cost": "0.00145",
                    },
                )

        path = request.url.path
        if path == "/api/telegram-miniapp/checkin/status":
            return httpx.Response(
                200,
                json={"success": True, "hasCheckedInToday": False, "amount": 0, "currencyUnit": "STARRY"},
            )
        if path == "/api/settings/site/public":
            return httpx.Response(200, json={"signInEnabled": "true", "currencyUnit": "STARRY"})
        if path == "/api/settings/verification/public":
            return httpx.Response(200, json=SAMPLE_VERIFICATION_TURNSTILE)
        if path == "/api/telegram-miniapp/checkin":
            # 确认同步了 2Captcha 返回的 userAgent 且提交了正确 token
            assert request.headers.get("User-Agent") == "Mozilla/5.0 TwoCaptchaUA/132"
            assert json.loads(request.content.decode("utf-8")) == {
                "verificationToken": "0.2cap_bocchi_token"
            }
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "message": "签到成功",
                    "amount": 3.21,
                    "currencyUnit": "STARRY",
                    "balance": 260.41,
                    "hasCheckedIn": True,
                },
            )
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data=SAMPLE_INIT_DATA)
    cfg = TelegramServiceConfig(
        name="結束バンド Emby",
        handler="bocchi",
        bot_username="Bocchi_the_Roc_bot",
        options={"enrich_info": False},
    )
    solver = create_captcha_solver(
        CaptchaSolverConfig(provider="2captcha", api_key="2cap-live-key", poll_interval=0.5),
        http_client=http,
    )
    assert solver is not None
    # 加速轮询
    solver.poll_interval = 0.01  # type: ignore[attr-defined]

    result = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2),
        cfg,
        "moko",
        captcha_solver=solver,
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 3.21
    assert result.total_points == 260.41
