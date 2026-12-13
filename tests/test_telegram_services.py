"""4 个活跃 Telegram 签到服务（Lily、ZDZ、Peach、Nebula）完整状态机测试。"""
import httpx

from autosignin.core.config import TelegramServiceConfig
from autosignin.core.http_client import RetryAsyncClient
from autosignin.core.result import CheckinStatus
from autosignin.services.telegram.lily import LilyHandler
from autosignin.services.telegram.nebula import NebulaHandler
from autosignin.services.telegram.peach import PeachHandler
from autosignin.services.telegram.zdz import ZdzHandler

from .conftest import FakeButton, FakeMedia, FakeMessage, FakeTelegramClient, FakeVisionRecognizer

FAKE_PNG = b"\x89PNG\r\n\x1a\nfake-png"


# ==================== Lily (DirectButtonFlow) ====================


async def test_lily_signin_success_and_ignores_old_history() -> None:
    # 历史记录里放一条昨日成功消息，确保不会被误读
    old_history = [FakeMessage(id=10, text="签到成功 | 99 金币\n当前持有 | 999 金币")]

    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            client.push_bot_message(
                text="欢迎使用 Lily 面板",
                buttons=[[FakeButton("📅 签到", b"do_checkin")]],
            )

    def on_click(client: FakeTelegramClient, msg_id: int, _data: bytes) -> None:
        client.delete_message(msg_id)
        client.push_bot_message(text="签到成功 | 2 金币\n当前持有 | 2129 金币")
        return None

    tg = FakeTelegramClient(initial_history=old_history, on_send=on_send, on_click=on_click)
    cfg = TelegramServiceConfig(name="Lily", handler="lily", bot_username="lilyembybot")
    handler = LilyHandler(tg.open_bot_session("lilyembybot", default_timeout=2), cfg, "主账号", timeout=2)

    result = await handler.run()
    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 2
    assert result.total_points == 2129
    assert result.points_unit == "金币"
    assert tg.marked_read_chats == ["lilyembybot"]


async def test_lily_already_signed_and_no_permission_callbacks() -> None:
    def on_send(client: FakeTelegramClient, _text: str, _sent_id: int) -> None:
        client.push_bot_message(text="面板", buttons=[[FakeButton("签到", b"sign")]])

    # 1. 已签到回调弹窗
    tg_already = FakeTelegramClient(
        on_send=on_send,
        on_click=lambda _c, _mid, _d: "您今天已经签到过了",
    )
    cfg = TelegramServiceConfig(name="Lily", handler="lily", bot_username="lilyembybot")
    res_already = await LilyHandler(tg_already.open_bot_session("lilyembybot", 2), cfg, "主账号", timeout=2).run()
    assert res_already.status == CheckinStatus.ALREADY_SIGNED

    # 2. 无权签到回调弹窗
    tg_denied = FakeTelegramClient(
        on_send=on_send,
        on_click=lambda _c, _mid, _d: "您无权签到",
    )
    res_denied = await LilyHandler(tg_denied.open_bot_session("lilyembybot", 2), cfg, "主账号", timeout=2).run()
    assert res_denied.status == CheckinStatus.FAILED
    assert res_denied.error == "无权签到"


async def test_lily_unknown_reply_never_fakes_success() -> None:
    def on_send(client: FakeTelegramClient, _text: str, _sent_id: int) -> None:
        client.push_bot_message(text="面板", buttons=[[FakeButton("签到", b"sign")]])

    def on_click(client: FakeTelegramClient, _mid: int, _d: bytes) -> None:
        client.push_bot_message(text="系统维护中，请稍后再试")
        return None

    tg = FakeTelegramClient(on_send=on_send, on_click=on_click)
    cfg = TelegramServiceConfig(name="Lily", handler="lily", bot_username="lilyembybot")
    result = await LilyHandler(tg.open_bot_session("lilyembybot", 2), cfg, "主账号", timeout=2).run()
    assert result.status == CheckinStatus.UNKNOWN
    assert not result.is_success


# ==================== 终点站 ZDZ (CaptchaButtonFlow) ====================


async def test_zdz_captcha_button_success() -> None:
    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/checkin":
            client.push_bot_message(
                caption="请在30秒内选择正确类别",
                photo=FakeMedia(FAKE_PNG, "image/png"),
                buttons=[[FakeButton("视频网站", b"opt_video"), FakeButton("购物网站", b"opt_shop")]],
            )

    def on_click(client: FakeTelegramClient, msg_id: int, data: bytes) -> None:
        assert data == b"opt_video"
        client.edit_bot_message(msg_id, text="签到成功！获得 8 积分，总分: 520")
        return None

    tg = FakeTelegramClient(on_send=on_send, on_click=on_click)
    vision = FakeVisionRecognizer(["视频网站"])
    cfg = TelegramServiceConfig(name="终点站", handler="zdz", bot_username="EmbyPublicBot")
    handler = ZdzHandler(
        tg.open_bot_session("EmbyPublicBot", 2),
        cfg,
        "主账号",
        vision=vision,
        timeout=2,
    )

    result = await handler.run()
    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 8
    assert result.total_points == 520


async def test_zdz_unmatched_ai_option_fails_safely() -> None:
    def on_send(client: FakeTelegramClient, _text: str, _sent_id: int) -> None:
        client.push_bot_message(
            caption="验证",
            photo=FakeMedia(FAKE_PNG, "image/png"),
            buttons=[[FakeButton("视频网站", b"opt1"), FakeButton("购物网站", b"opt2")]],
        )

    tg = FakeTelegramClient(on_send=on_send)
    vision = FakeVisionRecognizer(["完全不相关的胡言乱语"])
    cfg = TelegramServiceConfig(name="终点站", handler="zdz", bot_username="EmbyPublicBot")
    result = await ZdzHandler(
        tg.open_bot_session("EmbyPublicBot", 2), cfg, "主账号", vision=vision, timeout=2
    ).run()

    assert result.status == CheckinStatus.FAILED
    assert tg.clicked_callbacks == []  # 绝不乱点无关按钮


# ==================== Peach (CaptchaTextFlow) ====================


async def test_peach_captcha_retry_then_success() -> None:
    attempt = 0

    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        nonlocal attempt
        if text == "/start":
            client.push_bot_message(text="Peach 面板", buttons=[[FakeButton("签到", b"peach_sign")]])
        elif text == "BAD1":
            client.push_bot_message(text="验证码错误，请重新签到")
        elif text == "OK88":
            client.push_bot_message(text="签到成功，获得了 12积分\n总积分：1869")

    def on_click(client: FakeTelegramClient, _mid: int, _data: bytes) -> None:
        nonlocal attempt
        attempt += 1
        client.push_bot_message(caption="请输入验证码(不区分大小写)", photo=FakeMedia(FAKE_PNG))
        return None

    tg = FakeTelegramClient(on_send=on_send, on_click=on_click)
    vision = FakeVisionRecognizer(["bad-1", "ok 88"])
    cfg = TelegramServiceConfig(name="Peach", handler="peach", bot_username="peach_emby_bot")
    handler = PeachHandler(
        tg.open_bot_session("peach_emby_bot", 2),
        cfg,
        "主账号",
        vision=vision,
        timeout=2,
    )
    handler.retry_delay = 0.01

    result = await handler.run()
    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 12
    assert result.total_points == 1869
    assert attempt == 2


async def test_peach_already_signed_via_panel_edit() -> None:
    def on_send(client: FakeTelegramClient, _text: str, _sent_id: int) -> None:
        client.push_bot_message(text="Peach 面板", buttons=[[FakeButton("签到", b"peach_sign")]])

    def on_click(client: FakeTelegramClient, msg_id: int, _data: bytes) -> None:
        client.edit_bot_message(msg_id, text="您今天已经签到过了\n当前积分:1899", buttons=[])
        return None

    tg = FakeTelegramClient(on_send=on_send, on_click=on_click)
    vision = FakeVisionRecognizer([])
    cfg = TelegramServiceConfig(name="Peach", handler="peach", bot_username="peach_emby_bot")
    result = await PeachHandler(
        tg.open_bot_session("peach_emby_bot", 2), cfg, "主账号", vision=vision, timeout=2
    ).run()

    assert result.status == CheckinStatus.ALREADY_SIGNED
    assert result.total_points == 1899


# ==================== Nebula (MiniAppApiFlow) ====================


async def test_nebula_miniapp_checkin_success() -> None:
    info_calls = 0

    def http_handler(request: httpx.Request) -> httpx.Response:
        nonlocal info_calls
        assert request.headers["X-Initdata"] == "query_id=1&hash=ok"
        if request.url.path == "/api/v1/tg/info":
            info_calls += 1
            if info_calls == 1:
                return httpx.Response(200, json={"code": 200, "data": {"has_check_in": False, "balance": 100}})
            return httpx.Response(200, json={"code": 200, "data": {"has_check_in": True, "balance": 105}})
        if request.url.path == "/api/v1/tg/checkin":
            return httpx.Response(200, json={"code": 200, "message": "Success", "data": {"coin": 5}})
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data="query_id=1&hash=ok")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    result = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "主账号",
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 5
    assert result.total_points == 105
    assert result.points_unit == "牛币"


async def test_nebula_already_signed() -> None:
    def http_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 200,
                "data": {"has_check_in": True, "balance": 260, "next_check_in": "2026-12-14 00:00:00"},
            },
        )

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data="query_id=2")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    result = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "主账号",
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.ALREADY_SIGNED
    assert result.total_points == 260


async def test_zdz_missing_ai_key_and_already_signed() -> None:
    tg = FakeTelegramClient(
        on_send=lambda c, _t, _sid: c.push_bot_message(text="你今天已签到或签到机会已用完")
    )
    cfg = TelegramServiceConfig(name="终点站", handler="zdz", bot_username="EmbyPublicBot")

    # 1. 缺 AI 识别器直接返回 ERROR
    res_no_ai = await ZdzHandler(
        tg.open_bot_session("EmbyPublicBot", 2), cfg, "主账号", vision=None, timeout=2
    ).run()
    assert res_no_ai.status == CheckinStatus.ERROR

    # 2. 已签到直接返回 ALREADY_SIGNED
    res_already = await ZdzHandler(
        tg.open_bot_session("EmbyPublicBot", 2),
        cfg,
        "主账号",
        vision=FakeVisionRecognizer([]),
        timeout=2,
    ).run()
    assert res_already.status == CheckinStatus.ALREADY_SIGNED


async def test_peach_exhausts_retries_and_returns_failed() -> None:
    def on_send(client: FakeTelegramClient, text: str, _sid: int) -> None:
        if text == "/start":
            client.push_bot_message(text="Peach 面板", buttons=[[FakeButton("签到", b"sign")]])
        else:
            client.push_bot_message(text="验证码错误")

    def on_click(client: FakeTelegramClient, _mid: int, _data: bytes) -> None:
        client.push_bot_message(caption="请输入验证码", photo=FakeMedia(FAKE_PNG))
        return None

    tg = FakeTelegramClient(on_send=on_send, on_click=on_click)
    vision = FakeVisionRecognizer(["AAA1", "BBB2", "CCC3"])
    cfg = TelegramServiceConfig(
        name="Peach",
        handler="peach",
        bot_username="peach_emby_bot",
        options={"max_retries": 3},
    )
    handler = PeachHandler(
        tg.open_bot_session("peach_emby_bot", 2), cfg, "主账号", vision=vision, timeout=2
    )
    handler.retry_delay = 0.01

    result = await handler.run()
    assert result.status == CheckinStatus.FAILED
    assert result.error == "验证码错误"


async def test_nebula_failed_checkin_recheck_distinguishes_already_vs_error() -> None:
    # 场景：首次查未签到，签到返回 500 Failed to check in，二次查仍未签到 -> 必须判 FAILED 而非假已签到
    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/tg/info":
            return httpx.Response(200, json={"code": 200, "data": {"has_check_in": False, "balance": 50}})
        return httpx.Response(500, json={"code": 500, "message": "Failed to check in", "data": None})

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data="query_id=3")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    result = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "主账号",
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.FAILED

    # 场景：无法获取 initData -> 返回 ERROR
    tg_empty = FakeTelegramClient(web_app_init_data=None)
    res_err = await NebulaHandler(
        tg_empty.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", timeout=2
    ).run()
    assert res_err.status == CheckinStatus.ERROR
