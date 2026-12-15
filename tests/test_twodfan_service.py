"""2DFan 外部 HTTP 签到服务单元测试（覆盖 Cookie 直签、账密登录与 401 回退）。"""
import json

import httpx

from autosignin.core.config import ExternalServiceConfig
from autosignin.core.http_client import RetryAsyncClient
from autosignin.core.registry import discover_plugins, get_service_handler
from autosignin.core.result import CheckinReport, CheckinStatus
from autosignin.notifiers.telegram import render_telegram_html
from autosignin.services.http.twodfan import (
    TwoDFanHandler,
    build_signed_headers,
    extract_api_message,
    normalize_cookie_header,
)

SAMPLE_USER_INFO = {
    "id": 123456,
    "name": "demo_user",
    "avatar_url": "https://img.example.com/avatar.jpg",
    "created_at": "2024年06月18日",
    "points": 1951,
    "reputation": -1,
    "grade_i18n": "新人",
    "checkins_count": 894,
    "serial_checkins": 68,
    "checkin_rank": 696,
}


def test_twodfan_handler_registered_signature_and_cookie_normalization() -> None:
    discover_plugins(force=True)
    handler_cls = get_service_handler("2dfan", expected_channel="http")
    assert handler_cls is TwoDFanHandler

    # 对照接口分析文档 §3.3 公开假密钥示例向量验证签名算法精确一致
    headers = build_signed_headers(
        "EXAMPLE_KEY_DO_NOT_USE",
        "POST",
        "/api/checkins",
        timestamp="1797301487",
        nonce="Ab3dEf7h",
    )
    assert headers["X-App-Id"] == "app2dfan_official"
    assert headers["X-Api-Version"] == "2"
    assert headers["X-Signature"] == "70579a7e80e3e29552d01b0d7a5f0c9f395ee2e36c98ed83d250e2aa00692646"

    # Cookie 标准化：兼容完整键值对、Cookie/Set-Cookie 前缀、属性剥离、折行粘贴与裸 session 值（含短串 ==）
    assert normalize_cookie_header("_project_hgc_session=abc%3D%3D") == "_project_hgc_session=abc%3D%3D"
    assert normalize_cookie_header("Cookie: _project_hgc_session=abc") == "_project_hgc_session=abc"
    assert (
        normalize_cookie_header("Set-Cookie: _project_hgc_session=abc; path=/; HttpOnly; SameSite=Lax")
        == "_project_hgc_session=abc"
    )
    assert normalize_cookie_header("other=1; _project_hgc_session=abc") == "other=1; _project_hgc_session=abc"
    assert normalize_cookie_header("GFiWo4MJ%2Fxyz%3D%3D--iv--tag%3D%3D") == "_project_hgc_session=GFiWo4MJ%2Fxyz%3D%3D--iv--tag%3D%3D"
    assert normalize_cookie_header("GFiWo4MJ/xyz==--iv--tag==") == "_project_hgc_session=GFiWo4MJ/xyz==--iv--tag=="
    assert normalize_cookie_header("abc123==--iv--tag==") == "_project_hgc_session=abc123==--iv--tag=="
    assert normalize_cookie_header("abc123==") == "_project_hgc_session=abc123=="
    assert normalize_cookie_header("_project_hgc_session=line1\n  line2\r\n") == "_project_hgc_session=line1line2"
    assert normalize_cookie_header("   ") == ""

    assert extract_api_message({"message": ["用户名或密码错误。"], "success": False}) == "用户名或密码错误。"
    assert extract_api_message({"error": "Signature verification failed", "message": "Invalid signature"}) == "Invalid signature"


async def test_twodfan_cookie_direct_mode_success_already_and_no_userid() -> None:
    called_paths: list[str] = []

    def handler_fn(request: httpx.Request) -> httpx.Response:
        called_paths.append(request.url.path)
        assert request.headers.get("cookie") == "_project_hgc_session=raw_sess_val"
        if request.url.path == "/api/checkins":
            # 模拟服务端在响应中回写 Set-Cookie，验证不污染连接池
            return httpx.Response(
                200,
                json={"points": 1, "serial_checkins": 69, "checkins_count": 895},
                headers={"Set-Cookie": "_project_hgc_session=rotated_val; Path=/"},
            )
        if request.url.path == "/api/users/123456":
            return httpx.Response(
                200,
                json={**SAMPLE_USER_INFO, "points": 1952, "serial_checkins": 69, "checkins_count": 895},
            )
        return httpx.Response(404)

    # 1. Cookie + user_id：零登录直签 + 补全总积分与等级
    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler_fn))
    cfg = ExternalServiceConfig(
        name="2DFan",
        handler="2dfan",
        options={
            "signing_key": "TEST_KEY",
            "cookie": "raw_sess_val",  # 仅填裸值自动补前缀
            "user_id": 123456,
        },
    )
    res = await TwoDFanHandler(cfg, http, timeout=5).run()
    assert len(http._client.cookies) == 0
    await http.aclose()

    assert called_paths == ["/api/checkins", "/api/users/123456"]
    assert res.status == CheckinStatus.SUCCESS
    assert res.points_earned == 1
    assert res.total_points == 1952
    assert res.extra_info == {"连续签到": "69天", "累计签到": "895次", "等级": "新人"}

    # 校验推送 HTML 渲染
    report = CheckinReport()
    report.add_result(res)
    report.finalize()
    html_text = render_telegram_html(report)
    assert "<code>+1</code> 积分" in html_text
    assert "当前 <code>1952</code> 积分" in html_text

    # 2. 仅填 Cookie 不填 user_id：正常签到并跳过 /api/users/{id} 补查
    called_no_uid: list[str] = []

    def handler_already(request: httpx.Request) -> httpx.Response:
        called_no_uid.append(request.url.path)
        return httpx.Response(200, json={"points": 0, "checkins_count": 0, "serial_checkins": 0})

    http2 = RetryAsyncClient(timeout=5, max_retries=0)
    http2._client = httpx.AsyncClient(transport=httpx.MockTransport(handler_already))
    cfg_no_uid = ExternalServiceConfig(
        name="2DFan",
        handler="2dfan",
        options={"signing_key": "TEST_KEY", "cookie": "_project_hgc_session=raw_sess_val"},
    )
    res2 = await TwoDFanHandler(cfg_no_uid, http2, timeout=5).run()
    await http2.aclose()

    assert called_no_uid == ["/api/checkins"]
    assert res2.status == CheckinStatus.ALREADY_SIGNED
    assert res2.total_points is None
    assert res2.extra_info == {}


async def test_twodfan_cookie_401_expired_and_fallback_to_credentials() -> None:
    # 1. 仅配 Cookie 遇 401 -> 明确提示 Cookie 已失效，便于测出有效期
    http_exp = RetryAsyncClient(timeout=5, max_retries=0)
    http_exp._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(401, json={"message": ["请先登录"]}))
    )
    cfg_cookie_only = ExternalServiceConfig(
        name="2DFan",
        handler="2dfan",
        options={"signing_key": "KEY", "cookie": "_project_hgc_session=expired"},
    )
    res_exp = await TwoDFanHandler(cfg_cookie_only, http_exp, timeout=5).run()
    await http_exp.aclose()
    assert res_exp.status == CheckinStatus.FAILED
    assert "Cookie 已失效" in (res_exp.error or "")

    # 2. 同时配置 Cookie 与账密 -> 401 自动回退登录一次后重试签到并补查
    checkin_attempts = 0

    def handler_fallback(request: httpx.Request) -> httpx.Response:
        nonlocal checkin_attempts
        if request.url.path == "/api/checkins":
            checkin_attempts += 1
            if checkin_attempts == 1:
                assert request.headers.get("cookie") == "_project_hgc_session=expired"
                return httpx.Response(401, json={"message": ["请先登录"]})
            assert "_project_hgc_session=fresh_sess" in request.headers.get("cookie", "")
            return httpx.Response(200, json={"points": 0, "checkins_count": 0, "serial_checkins": 0})
        if request.url.path == "/api/users/sign_in":
            return httpx.Response(
                200,
                json={"id": 123456, "name": "demo_user"},
                headers={"Set-Cookie": "_project_hgc_session=fresh_sess; Path=/"},
            )
        if request.url.path == "/api/users/123456":
            return httpx.Response(200, json=SAMPLE_USER_INFO)
        return httpx.Response(404)

    http_fb = RetryAsyncClient(timeout=5, max_retries=0)
    http_fb._client = httpx.AsyncClient(transport=httpx.MockTransport(handler_fallback))
    cfg_both = ExternalServiceConfig(
        name="2DFan",
        handler="2dfan",
        options={
            "signing_key": "KEY",
            "cookie": "_project_hgc_session=expired",
            "username": "demo_user",
            "password": "secret",
        },
    )
    res_fb = await TwoDFanHandler(cfg_both, http_fb, timeout=5).run()
    await http_fb.aclose()

    assert checkin_attempts == 2
    assert res_fb.status == CheckinStatus.ALREADY_SIGNED
    assert res_fb.total_points == 1951
    assert res_fb.extra_info == {
        "提示": "Cookie已失效(已账密回退)",
        "连续签到": "68天",
        "累计签到": "894次",
        "等级": "新人",
    }


async def test_twodfan_credentials_mode_special_password_and_optional_at() -> None:
    special_pass = "p@ss!w.ord&1=2 "  # 含特殊字符与尾随空格，必须原样发送且参与签名

    def handler_fn(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/static/token":
            return httpx.Response(200, json={"token": "abcdef0123456789abcd", "expired_at": "1797366311"})
        if request.url.path == "/api/users/sign_in":
            assert request.headers.get("access-token") == "abcdef0123456789abcd"
            body = json.loads(request.content.decode("utf-8"))
            assert body == {"login": "demo_user", "password": special_pass}
            expected = build_signed_headers(
                "TEST_SIGNING_KEY",
                "POST",
                "/api/users/sign_in",
                {"login": "demo_user", "password": special_pass},
                timestamp=request.headers["x-timestamp"],
                nonce=request.headers["x-nonce"],
            )
            assert request.headers["x-signature"] == expected["X-Signature"]
            return httpx.Response(
                200,
                json={"id": 123456, "name": "demo_user"},
                headers={"Set-Cookie": "_project_hgc_session=sess_abc; Path=/; HttpOnly"},
            )
        if request.url.path == "/api/checkins":
            assert "_project_hgc_session=sess_abc" in request.headers.get("cookie", "")
            return httpx.Response(200, json={"points": 0, "checkins_count": 0, "serial_checkins": 0})
        if request.url.path == "/api/users/123456":
            return httpx.Response(200, json=SAMPLE_USER_INFO)
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler_fn))
    cfg = ExternalServiceConfig(
        name="2DFan",
        handler="2dfan",
        options={
            "login": "demo_user",
            "password": special_pass,
            "signing_key": "TEST_SIGNING_KEY",
            "fetch_access_token": True,
        },
    )
    res = await TwoDFanHandler(cfg, http, timeout=5).run()
    assert len(http._client.cookies) == 0
    await http.aclose()

    assert res.status == CheckinStatus.ALREADY_SIGNED
    assert res.total_points == 1951
    assert res.extra_info == {"连续签到": "68天", "累计签到": "894次", "等级": "新人"}


async def test_twodfan_retries_invalid_signature_and_enrich_degrades() -> None:
    checkin_nonces: list[str] = []

    def handler_fn(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkins":
            checkin_nonces.append(request.headers["x-nonce"])
            if len(checkin_nonces) == 1:
                return httpx.Response(
                    403,
                    json={"error": "Signature verification failed", "message": "Invalid signature"},
                )
            return httpx.Response(200, json={"points": 2, "serial_checkins": 5, "checkins_count": 20})
        if request.url.path == "/api/users/88":
            return httpx.Response(500, text="server busy")
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler_fn))
    cfg = ExternalServiceConfig(
        name="2DFan",
        handler="2dfan",
        options={
            "signing_key": "KEY",
            "cookie": "_project_hgc_session=ok_sess",
            "user_id": 88,
            "signature_retries": 1,
        },
    )
    handler = TwoDFanHandler(cfg, http, timeout=5)
    handler.signature_retry_delay = 0.0
    res = await handler.run()
    await http.aclose()

    assert res.status == CheckinStatus.SUCCESS
    assert res.points_earned == 2
    assert res.total_points is None
    assert res.extra_info == {"连续签到": "5天", "累计签到": "20次"}
    assert len(checkin_nonces) == 2

    # 2. 偶发 403 Invalid signature 重试耗尽 -> FAILED 并提示检查 signing_key
    http_403 = RetryAsyncClient(timeout=5, max_retries=0)
    http_403._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                403,
                json={"error": "Signature verification failed", "message": "Invalid signature"},
            )
        )
    )
    handler_403 = TwoDFanHandler(cfg, http_403, timeout=5)
    handler_403.signature_retry_delay = 0.0
    res_403 = await handler_403.run()
    await http_403.aclose()
    assert res_403.status == CheckinStatus.FAILED
    assert "signing_key" in (res_403.error or "")

    # 3. 签到接口 502 -> ERROR
    http_502 = RetryAsyncClient(timeout=5, max_retries=0)
    http_502._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(502, text="Bad Gateway"))
    )
    res_502 = await TwoDFanHandler(cfg, http_502, timeout=5).run()
    await http_502.aclose()
    assert res_502.status == CheckinStatus.ERROR
    assert "502" in (res_502.error or "")


async def test_twodfan_validation_errors_unknown_and_timeout() -> None:
    # 1. 配置校验
    http_dummy = RetryAsyncClient(timeout=5, max_retries=0)
    http_dummy._client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200)))
    for bad_opts, expected_kw in (
        ({"cookie": "s"}, "signing_key"),
        ({"signing_key": "k"}, "options.cookie"),
        ({"signing_key": "k", "username": "u"}, "options.cookie"),
        ({"signing_key": "k", "cookie": "s", "base_url": "ftp://bad"}, "base_url"),
    ):
        cfg_bad = ExternalServiceConfig(name="2DFan", handler="2dfan", options=bad_opts)
        r = await TwoDFanHandler(cfg_bad, http_dummy, timeout=5).run()
        assert r.status == CheckinStatus.ERROR
        assert expected_kw in (r.error or "")
    await http_dummy.aclose()

    # 2. 登录 422 账号或密码错误 -> FAILED
    http_422 = RetryAsyncClient(timeout=5, max_retries=0)
    http_422._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(422, json={"message": ["用户名或密码错误。"], "success": False})
        )
    )
    r_422 = await TwoDFanHandler(
        ExternalServiceConfig(
            name="2DFan",
            handler="2dfan",
            options={"username": "u", "password": "p", "signing_key": "k"},
        ),
        http_422,
        timeout=5,
    ).run()
    await http_422.aclose()
    assert r_422.status == CheckinStatus.FAILED
    assert "用户名或密码错误" in (r_422.error or "")

    # 3. 非预期签到结构（points 为 bool）-> 严格 UNKNOWN，绝不假成功
    http_unk = RetryAsyncClient(timeout=5, max_retries=0)
    http_unk._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"points": True}))
    )
    r_unk = await TwoDFanHandler(
        ExternalServiceConfig(
            name="2DFan",
            handler="2dfan",
            options={"cookie": "s", "signing_key": "k"},
        ),
        http_unk,
        timeout=5,
    ).run()
    await http_unk.aclose()
    assert r_unk.status == CheckinStatus.UNKNOWN
    assert not r_unk.is_success

    # 4. 超时 -> TIMEOUT
    def raise_timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated timeout")

    http_to = RetryAsyncClient(timeout=5, max_retries=0)
    http_to._client = httpx.AsyncClient(transport=httpx.MockTransport(raise_timeout))
    r_to = await TwoDFanHandler(
        ExternalServiceConfig(
            name="2DFan",
            handler="2dfan",
            options={"cookie": "s", "signing_key": "k"},
        ),
        http_to,
        timeout=5,
    ).run()
    await http_to.aclose()
    assert r_to.status == CheckinStatus.TIMEOUT


async def test_twodfan_cookie_isolation_across_multiple_accounts() -> None:
    """两个 2DFan Cookie 账号共享同一 RetryAsyncClient 时必须隔离各自 Cookie"""
    seen_cookies: list[str] = []

    def handler_fn(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/checkins":
            seen_cookies.append(request.headers.get("cookie", ""))
            return httpx.Response(
                200,
                json={"points": 0, "checkins_count": 0, "serial_checkins": 0},
                headers={"Set-Cookie": "_project_hgc_session=server_rotated; Path=/"},
            )
        return httpx.Response(404)

    shared_http = RetryAsyncClient(timeout=5, max_retries=0)
    shared_http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler_fn))

    for sess in ("sess_acc1", "sess_acc2"):
        cfg = ExternalServiceConfig(
            name=f"2DFan-{sess}",
            handler="2dfan",
            options={"signing_key": "KEY", "cookie": f"_project_hgc_session={sess}"},
        )
        res = await TwoDFanHandler(cfg, shared_http, timeout=5).run()
        assert res.status == CheckinStatus.ALREADY_SIGNED

    await shared_http.aclose()
    assert seen_cookies == [
        "_project_hgc_session=sess_acc1",
        "_project_hgc_session=sess_acc2",
    ]
