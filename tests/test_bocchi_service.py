"""結束バンド（Bocchi）Emby 签到服务单元测试（仅对接 ZFC-Digital/cf-clearance-scraper）。"""
import base64
import json
from urllib.parse import quote

import httpx

from autosignin.core.config import TelegramServiceConfig
from autosignin.core.http_client import RetryAsyncClient
from autosignin.core.registry import discover_plugins, get_service_handler
from autosignin.core.result import CheckinReport, CheckinStatus
from autosignin.notifiers.telegram import render_telegram_html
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

# ZFC-Digital/cf-clearance-scraper reqValidate.js 允许的唯一顶层字段集合
ALLOWED_SCRAPER_KEYS = {"mode", "url", "siteKey", "authToken", "proxy"}


def test_bocchi_handler_registered() -> None:
    discover_plugins(force=True)
    cls = get_service_handler("bocchi", expected_channel="telegram")
    assert cls is BocchiHandler


async def test_bocchi_already_signed_direct_without_scraper_and_renders_decimal_html() -> None:
    scraper_called = False

    def http_handler(request: httpx.Request) -> httpx.Response:
        nonlocal scraper_called
        if request.url.host == "scraper.local":
            scraper_called = True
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
        options={"cf_clearance_scraper": "http://scraper.local:3000"},
    )

    result = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg, "moko", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert not scraper_called  # 正常已签到全程直连，绝不调用 cf-clearance-scraper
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


async def test_bocchi_turnstile_min_strict_schema_with_auth_and_proxy() -> None:
    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "scraper.local":
            assert request.url.path == "/cf-clearance-scraper"
            body = json.loads(request.content.decode("utf-8"))
            assert set(body.keys()) <= ALLOWED_SCRAPER_KEYS
            assert body == {
                "mode": "turnstile-min",
                "url": "https://mambo-hachimi.biliblili.uk/telegram-miniapp",
                "siteKey": "0x4AAAAAAB5_0tUcL7Homqv5",
                "authToken": "my-secret-auth",
                "proxy": {
                    "host": "10.0.0.2",
                    "port": 7890,
                    "username": "u1",
                    "password": "p1",
                },
            }
            return httpx.Response(200, json={"code": 200, "token": "1.BSAhlbbVDU_valid_token_len"})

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
                "verificationToken": "1.BSAhlbbVDU_valid_token_len"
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
        options={
            "cf_clearance_scraper": {
                "url": "http://scraper.local:3000/",
                "auth_token": "my-secret-auth",
                "timeout": 45,
                "proxy": {
                    "host": "10.0.0.2",
                    "port": "7890",
                    "username": "u1",
                    "password": "p1",
                },
            }
        },
    )

    result = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg, "moko", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 4.27
    assert result.total_points == 257.2
    assert result.extra_info["会员等级"] == "会员 (Lv.1)"


async def test_bocchi_waf_session_on_demand_handles_null_header_and_duplicate_checkin() -> None:
    status_calls = 0

    def http_handler(request: httpx.Request) -> httpx.Response:
        nonlocal status_calls
        if request.url.host == "scraper.local":
            body = json.loads(request.content.decode("utf-8"))
            assert set(body.keys()) <= ALLOWED_SCRAPER_KEYS
            if body["mode"] == "waf-session":
                assert body == {
                    "mode": "waf-session",
                    "url": "https://mambo-hachimi.biliblili.uk/telegram-miniapp",
                }
                return httpx.Response(
                    200,
                    json={
                        "code": 200,
                        "cookies": [
                            {"name": "cf_clearance", "value": "cf_tok_999"},
                            {"name": "server_name_session", "value": "sess_1"},
                        ],
                        "headers": {
                            "upgrade-insecure-requests": "1",
                            "user-agent": "Mozilla/5.0 Chrome/132.0.0.0",
                            "sec-ch-ua": '"Not A(Brand";v="8", "Chromium";v="132"',
                            "sec-ch-ua-mobile": "?0",
                            "sec-ch-ua-platform": '"Linux"',
                            "accept-language": None,  # 模拟 wafSession.js findAcceptLanguage 失败返回 null
                        },
                    },
                )
            return httpx.Response(200, json={"code": 200, "token": "1.token_for_dup_check"})

        path = request.url.path
        if path == "/api/telegram-miniapp/checkin/status":
            status_calls += 1
            if status_calls == 1:
                return httpx.Response(
                    403,
                    headers={"content-type": "text/html", "cf-mitigated": "challenge"},
                    text="<html><title>Just a moment...</title></html>",
                )
            assert request.headers.get("Cookie") == "cf_clearance=cf_tok_999; server_name_session=sess_1"
            assert request.headers.get("User-Agent") == "Mozilla/5.0 Chrome/132.0.0.0"
            assert request.headers.get("sec-ch-ua-platform") == '"Linux"'
            assert "upgrade-insecure-requests" not in {k.lower() for k in request.headers}
            assert "accept-language" not in {k.lower() for k in request.headers}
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

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data=SAMPLE_INIT_DATA)
    cfg = TelegramServiceConfig(
        name="結束バンド Emby",
        handler="bocchi",
        bot_username="Bocchi_the_Roc_bot",
        options={
            "enrich_info": False,
            "cf_clearance_scraper": "http://scraper.local:3000/cf-clearance-scraper",
        },
    )

    res = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg, "moko", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert res.status == CheckinStatus.ALREADY_SIGNED
    assert res.total_points == 257.2
    assert res.extra_info["今日已获"] == "+4.27 STARRY"
    assert status_calls == 2


async def test_bocchi_scraper_errors_and_missing_config() -> None:
    tg = FakeTelegramClient(web_app_init_data=SAMPLE_INIT_DATA)

    def make_base_handler(scraper_resp: httpx.Response):
        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "scraper.local":
                return scraper_resp
            path = request.url.path
            if path == "/api/telegram-miniapp/checkin/status":
                return httpx.Response(200, json={"success": True, "hasCheckedInToday": False, "amount": 0})
            if path == "/api/settings/site/public":
                return httpx.Response(200, json={"signInEnabled": "true"})
            if path == "/api/settings/verification/public":
                return httpx.Response(200, json=SAMPLE_VERIFICATION_TURNSTILE)
            return httpx.Response(404)

        return _handler

    # 1. 未配置 cf_clearance_scraper -> 明确 FAILED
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
    assert "cf_clearance_scraper" in (res_no.error or "")

    cfg_scraper = TelegramServiceConfig(
        name="結束バンド Emby",
        handler="bocchi",
        bot_username="Bocchi_the_Roc_bot",
        options={"cf_clearance_scraper": "http://scraper.local:3000"},
    )

    # 2. HTTP 401 authToken 校验失败 -> ERROR
    http_401 = RetryAsyncClient(timeout=5, max_retries=0)
    http_401._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            make_base_handler(httpx.Response(401, json={"code": 401, "message": "Unauthorized"}))
        )
    )
    res_401 = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg_scraper, "moko", http_client=http_401, timeout=2
    ).run()
    await http_401.aclose()
    assert res_401.status == CheckinStatus.ERROR
    assert "401" in (res_401.error or "")

    # 3. HTTP 429 并发满 -> FAILED
    http_429 = RetryAsyncClient(timeout=5, max_retries=0)
    http_429._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            make_base_handler(httpx.Response(429, json={"code": 429, "message": "Too Many Requests"}))
        )
    )
    res_429 = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg_scraper, "moko", http_client=http_429, timeout=2
    ).run()
    await http_429.aclose()
    assert res_429.status == CheckinStatus.FAILED
    assert "429" in (res_429.error or "")

    # 4. HTTP 500 且无 message 字段（服务端 reject 字符串时的真实返回）-> FAILED 并带清晰兜底说明
    http_500 = RetryAsyncClient(timeout=5, max_retries=0)
    http_500._client = httpx.AsyncClient(
        transport=httpx.MockTransport(make_base_handler(httpx.Response(500, json={"code": 500})))
    )
    res_500 = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg_scraper, "moko", http_client=http_500, timeout=2
    ).run()
    await http_500.aclose()
    assert res_500.status == CheckinStatus.FAILED
    assert "HTTP 500" in (res_500.error or "")


async def test_bocchi_no_turnstile_custom_captcha_and_edge_cases() -> None:
    tg = FakeTelegramClient(web_app_init_data=SAMPLE_INIT_DATA)
    cfg = TelegramServiceConfig(
        name="結束バンド Emby", handler="bocchi", bot_username="Bocchi_the_Roc_bot"
    )

    # 1. 关闭验证 + 补查失败静默降级（不覆盖 SUCCESS）
    def http_none_degrade(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/telegram-miniapp/checkin/status":
            return httpx.Response(200, json={"success": True, "hasCheckedInToday": False, "amount": 0})
        if path == "/api/settings/site/public":
            return httpx.Response(200, json={"signInEnabled": "true"})
        if path == "/api/settings/verification/public":
            return httpx.Response(200, json=SAMPLE_VERIFICATION_NONE)
        if path == "/api/telegram-miniapp/checkin":
            return httpx.Response(200, json={"success": True, "amount": 2.35, "balance": 255.28})
        return httpx.Response(500, text="busy")

    http_nd = RetryAsyncClient(timeout=5, max_retries=0)
    http_nd._client = httpx.AsyncClient(transport=httpx.MockTransport(http_none_degrade))
    res_nd = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg, "moko", http_client=http_nd, timeout=2
    ).run()
    await http_nd.aclose()
    assert res_nd.status == CheckinStatus.SUCCESS
    assert res_nd.points_earned == 2.35
    assert res_nd.total_points == 255.28

    # 2. custom_captcha 复用框架 AI 视觉识别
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
            options={"enrich_info": False},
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

    # 3. 站点关闭签到 -> FAILED；未知响应缺 amount -> UNKNOWN 且敏感字段脱敏
    def http_unknown(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/telegram-miniapp/checkin/status":
            return httpx.Response(200, json={"success": True, "hasCheckedInToday": False, "amount": 0})
        if path == "/api/settings/site/public":
            return httpx.Response(200, json={"signInEnabled": "true"})
        if path == "/api/settings/verification/public":
            return httpx.Response(200, json=SAMPLE_VERIFICATION_NONE)
        if path == "/api/telegram-miniapp/checkin":
            return httpx.Response(200, json={"success": True, "token": "SECRET_TOK", "authToken": "SECRET_AUTH"})
        return httpx.Response(404)

    http_u = RetryAsyncClient(timeout=5, max_retries=0)
    http_u._client = httpx.AsyncClient(transport=httpx.MockTransport(http_unknown))
    res_u = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg, "moko", http_client=http_u, timeout=2
    ).run()
    await http_u.aclose()
    assert res_u.status == CheckinStatus.UNKNOWN
    assert "SECRET_TOK" not in res_u.message
    assert "SECRET_AUTH" not in res_u.message

    tg_empty = FakeTelegramClient(web_app_init_data=None)
    res_err = await BocchiHandler(
        tg_empty.open_bot_session("Bocchi_the_Roc_bot", 2), cfg, "moko", timeout=2
    ).run()
    assert res_err.status == CheckinStatus.ERROR


async def test_bocchi_review_fixes_cookie_isolation_fragment_503_and_invalid_config() -> None:
    # 1. 多账号复用同一 RetryAsyncClient 时隔离 server_name_session Cookie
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
    tg = FakeTelegramClient(web_app_init_data=SAMPLE_INIT_DATA)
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
    assert seen_cookies[0] == ""  # 账号 B 首个请求绝不残留账号 A 的 Cookie

    # 2. web_app_url 含 #fragment 时自动剥离 + 503 全页 CF 盾立即切 waf-session（不空等 max_retries）
    status_hits = 0

    def http_503_and_fragment(request: httpx.Request) -> httpx.Response:
        nonlocal status_hits
        if request.url.host == "scraper.local":
            body = json.loads(request.content.decode("utf-8"))
            assert "#" not in body["url"]
            assert body["url"] == "https://mirror.example.com/telegram-miniapp"
            if body["mode"] == "waf-session":
                return httpx.Response(
                    200,
                    json={
                        "code": 200,
                        "cookies": [{"name": "cf_clearance", "value": "cf_503_ok"}],
                        "headers": {"user-agent": "Mozilla/5.0 Chrome/132"},
                    },
                )
            return httpx.Response(200, json={"code": 200, "token": "1.fragment_stripped_tok"})

        if request.url.path == "/api/telegram-miniapp/checkin/status":
            status_hits += 1
            if status_hits == 1:
                return httpx.Response(
                    503,
                    headers={"content-type": "text/html", "cf-mitigated": "challenge"},
                    text="<html><title>Just a moment...</title></html>",
                )
            # 第二次为过盾后查询未签，第三次为重复签到兜底二次核验
            if status_hits == 2:
                return httpx.Response(200, json={"success": True, "hasCheckedInToday": False, "amount": 0})
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "hasCheckedInToday": True,
                    "amount": 3.5,
                    "currencyUnit": "STARRY",
                    "checkInTime": "2026-12-14T12:32:55.934Z",
                },
            )
        if request.url.path == "/api/settings/site/public":
            return httpx.Response(200, json={"signInEnabled": "true"})
        if request.url.path == "/api/settings/verification/public":
            return httpx.Response(200, json=SAMPLE_VERIFICATION_TURNSTILE)
        if request.url.path == "/api/telegram-miniapp/checkin":
            # 模拟未带 hasCheckedIn 字段、仅带文案的已签到返回 -> 走二次核验并回填今日已获与签到时间
            return httpx.Response(400, json={"success": False, "message": "今日已签到"})
        if request.url.path == "/api/telegram-miniapp/auth":
            return httpx.Response(200, json=SAMPLE_AUTH_RESPONSE)
        return httpx.Response(404)

    http_503 = RetryAsyncClient(timeout=5, max_retries=2, backoff_base=0.01)
    http_503._client = httpx.AsyncClient(transport=httpx.MockTransport(http_503_and_fragment))
    cfg_frag = TelegramServiceConfig(
        name="結束バンド Emby",
        handler="bocchi",
        bot_username="Bocchi_the_Roc_bot",
        options={
            "web_app_url": "https://mirror.example.com/telegram-miniapp#checkin",
            "enrich_info": False,
            "cf_clearance_scraper": "http://scraper.local:3000",
        },
    )
    res_503 = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg_frag, "moko", http_client=http_503, timeout=2
    ).run()
    await http_503.aclose()

    assert status_hits == 3  # 1 次 503 盾立刻切 waf-session（绝不撞 3 次 503）+ 1 次正常查 + 1 次二次核验
    assert res_503.status == CheckinStatus.ALREADY_SIGNED
    assert res_503.extra_info["今日已获"] == "+3.5 STARRY"
    assert res_503.extra_info["签到时间"] == _format_local_datetime("2026-12-14T12:32:55.934Z")

    # 3. cf_clearance_scraper 格式错误（如缺 http://）直接报 ERROR 明确提示；非法 max_captcha_retries 不崩溃
    def http_turnstile_only(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/telegram-miniapp/checkin/status":
            return httpx.Response(200, json={"success": True, "hasCheckedInToday": False, "amount": 0})
        if request.url.path == "/api/settings/site/public":
            return httpx.Response(200, json={"signInEnabled": "true"})
        if request.url.path == "/api/settings/verification/public":
            return httpx.Response(200, json=SAMPLE_VERIFICATION_TURNSTILE)
        return httpx.Response(404)

    http_bad = RetryAsyncClient(timeout=5, max_retries=0)
    http_bad._client = httpx.AsyncClient(transport=httpx.MockTransport(http_turnstile_only))
    cfg_bad = TelegramServiceConfig(
        name="結束バンド Emby",
        handler="bocchi",
        bot_username="Bocchi_the_Roc_bot",
        options={"cf_clearance_scraper": "2.26.201.173:3000"},
    )
    res_bad = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2), cfg_bad, "moko", http_client=http_bad, timeout=2
    ).run()
    await http_bad.aclose()
    assert res_bad.status == CheckinStatus.ERROR
    assert "http://" in (res_bad.error or "")

    # 非法 max_captcha_retries="bad" 时安全回退默认 3 次，不抛 ValueError
    def http_bad_retries(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/telegram-miniapp/checkin/status":
            return httpx.Response(200, json={"success": True, "hasCheckedInToday": False, "amount": 0})
        if request.url.path == "/api/settings/site/public":
            return httpx.Response(200, json={"signInEnabled": "true"})
        if request.url.path == "/api/settings/verification/public":
            return httpx.Response(200, json={"checkin": {"type": "custom_captcha", "enabled": True}})
        if request.url.path == "/api/captcha/generate":
            return httpx.Response(
                200,
                json={"success": True, "data": {"sessionId": "c1", "imageData": FAKE_PNG_DATA_URL}},
            )
        if request.url.path == "/api/captcha/verify":
            return httpx.Response(200, json={"success": False})
        return httpx.Response(404)

    http_mr = RetryAsyncClient(timeout=5, max_retries=0)
    http_mr._client = httpx.AsyncClient(transport=httpx.MockTransport(http_bad_retries))
    vision = FakeVisionRecognizer(["A1", "B2", "C3"])
    res_mr = await BocchiHandler(
        tg.open_bot_session("Bocchi_the_Roc_bot", 2),
        TelegramServiceConfig(
            name="結束バンド Emby",
            handler="bocchi",
            bot_username="Bocchi_the_Roc_bot",
            options={"max_captcha_retries": "bad"},
        ),
        "moko",
        vision=vision,
        http_client=http_mr,
        timeout=2,
    ).run()
    await http_mr.aclose()
    assert res_mr.status == CheckinStatus.FAILED
    assert len(vision.calls) == 3
