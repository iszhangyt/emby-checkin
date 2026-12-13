"""活跃 Telegram 签到服务（Lily、ZDZ、Peach、Nebula、ZPR）完整状态机测试。"""
import json
import httpx

from autosignin.core.config import TelegramServiceConfig
from autosignin.core.http_client import RetryAsyncClient
from autosignin.core.result import CheckinStatus
from autosignin.services.telegram.lily import LilyHandler
from autosignin.services.telegram.nebula import NebulaHandler
from autosignin.services.telegram.peach import PeachHandler
from autosignin.services.telegram.zdz import ZdzHandler
from autosignin.services.telegram.zpr import ZprHandler

from .conftest import FakeButton, FakeMedia, FakeMessage, FakeTelegramClient, FakeVisionRecognizer

FAKE_PNG = b"\x89PNG\r\n\x1a\nfake-png"


# ==================== Lily (DirectButtonFlow + /myinfo 补查) ====================

LILY_MYINFO_NORMAL = (
    "· 🍉 TG&名称 | ***\n"
    "· 🍒 识别のID | ***\n"
    "· 🍓 当前状态 | 正常\n"
    "· 🍥 持有金币 | 1529\n"
    "· 💠 账号名称 | ***\n"
    "· 🚨 到期时间 | 2026-12-15 01:30:00\n"
    "· 🛡️ 保号策略 | 续期保号\n"
    "· 📝 策略说明 | 到期自动扣除100金币续期30天\n"
    "· 🔋 最近活动 | 2026-05-18 01:52:15"
)


async def test_lily_signin_success_with_myinfo_enrich_and_ignores_old_history() -> None:
    # 历史记录里放一条昨日成功消息，确保不会被误读
    old_history = [FakeMessage(id=10, text="🎉 签到成功 | 99 金币\n💴 当前持有 | 999 金币\n⏳ 签到日期 | 2026-12-12")]

    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            client.push_bot_message(
                text="✨ 只有你想见我的时候我们的相遇才有意义\n\n🍉你好鸭 *** 请选择功能👇",
                buttons=[[FakeButton("🎯 签到", b"checkin")]],
            )
        elif text == "/myinfo":
            client.push_bot_message(text=LILY_MYINFO_NORMAL)

    def on_click(client: FakeTelegramClient, msg_id: int, _data: bytes) -> str:
        # 真实线上时序（2026-12-14 实测）：删原面板 + 发金币新消息 + 返回通用回调弹窗 "✔️ Done!"
        client.delete_message(msg_id)
        client.push_bot_message(
            text="🎉 签到成功 | 3 金币\n💴 当前持有 | 1532 金币\n⏳ 签到日期 | 2026-12-14"
        )
        return "✔️ Done!"

    tg = FakeTelegramClient(initial_history=old_history, on_send=on_send, on_click=on_click)
    cfg = TelegramServiceConfig(name="Lily", handler="lily", bot_username="lilyembybot")
    handler = LilyHandler(tg.open_bot_session("lilyembybot", default_timeout=2), cfg, "主账号", timeout=2)

    result = await handler.run()
    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 3
    assert result.total_points == 1532
    assert result.points_unit == "金币"
    assert result.extra_info == {"到期": "2026-12-15 01:30"}
    assert tg.marked_read_chats == ["lilyembybot"]


async def test_lily_ignores_concurrent_system_notifications_and_respects_enrich_toggle() -> None:
    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            # 模拟并发系统到期推送先于主面板到达
            client.push_bot_message(text="账号即将到期，到期时间为：2026-12-15 01:30:00")
            client.push_bot_message(
                text="✨ 只有你想见我的时候我们的相遇才有意义",
                buttons=[[FakeButton("🎯 签到", b"checkin")]],
            )
        elif text == "/myinfo":
            client.push_bot_message(text="账号即将到期，到期时间为：2026-12-15 01:30:00")
            client.push_bot_message(text=LILY_MYINFO_NORMAL)

    # 1. 并发系统推送不影响主面板识别与 /myinfo 补查
    tg = FakeTelegramClient(
        on_send=on_send,
        on_click=lambda _c, _mid, _d: "⭕ 您今天已经签到过了！签到是无聊的活动哦。",
    )
    cfg = TelegramServiceConfig(name="Lily", handler="lily", bot_username="lilyembybot")
    res = await LilyHandler(tg.open_bot_session("lilyembybot", 2), cfg, "主账号", timeout=2).run()
    assert res.status == CheckinStatus.ALREADY_SIGNED
    assert res.total_points == 1529
    assert res.extra_info == {"到期": "2026-12-15 01:30"}

    # 2. options.enrich_info="false"（字符串布尔）可正常关闭补查
    tg_no_enrich = FakeTelegramClient(
        on_send=on_send,
        on_click=lambda _c, _mid, _d: "⭕ 您今天已经签到过了！签到是无聊的活动哦。",
    )
    cfg_off = TelegramServiceConfig(
        name="Lily",
        handler="lily",
        bot_username="lilyembybot",
        options={"enrich_info": "false"},
    )
    res_off = await LilyHandler(tg_no_enrich.open_bot_session("lilyembybot", 2), cfg_off, "主账号", timeout=2).run()
    assert res_off.status == CheckinStatus.ALREADY_SIGNED
    assert "/myinfo" not in tg_no_enrich.sent_texts


async def test_lily_already_signed_enriches_balance_and_abnormal_status() -> None:
    abnormal_info = LILY_MYINFO_NORMAL.replace("当前状态 | 正常", "当前状态 | 已封禁")

    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            client.push_bot_message(text="面板", buttons=[[FakeButton("🎯 签到", b"checkin")]])
        elif text == "/myinfo":
            client.push_bot_message(text=abnormal_info)

    # 1. 已签到回调弹窗 -> 自动补查 /myinfo 拿到金币余额、到期时间与异常状态告警
    tg_already = FakeTelegramClient(
        on_send=on_send,
        on_click=lambda _c, _mid, _d: "⭕ 您今天已经签到过了！签到是无聊的活动哦。",
    )
    cfg = TelegramServiceConfig(name="Lily", handler="lily", bot_username="lilyembybot")
    res_already = await LilyHandler(tg_already.open_bot_session("lilyembybot", 2), cfg, "主账号", timeout=2).run()
    assert res_already.status == CheckinStatus.ALREADY_SIGNED
    assert res_already.total_points == 1529
    assert res_already.extra_info == {"到期": "2026-12-15 01:30", "状态": "已封禁"}

    # 2. 无权签到回调弹窗（不触发 /myinfo 补查）
    tg_denied = FakeTelegramClient(
        on_send=on_send,
        on_click=lambda _c, _mid, _d: "您无权签到",
    )
    res_denied = await LilyHandler(tg_denied.open_bot_session("lilyembybot", 2), cfg, "主账号", timeout=2).run()
    assert res_denied.status == CheckinStatus.FAILED
    assert res_denied.error == "无权签到"
    assert "/myinfo" not in tg_denied.sent_texts


async def test_lily_myinfo_enrich_failure_degrades_gracefully() -> None:
    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            client.push_bot_message(text="面板", buttons=[[FakeButton("🎯 签到", b"checkin")]])
        elif text == "/myinfo":
            raise RuntimeError("模拟补查网络异常")

    tg = FakeTelegramClient(
        on_send=on_send,
        on_click=lambda _c, _mid, _d: "⭕ 您今天已经签到过了！签到是无聊的活动哦。",
    )
    cfg = TelegramServiceConfig(name="Lily", handler="lily", bot_username="lilyembybot")
    result = await LilyHandler(tg.open_bot_session("lilyembybot", 2), cfg, "主账号", timeout=2).run()

    # 补查异常绝不影响主签到结果
    assert result.status == CheckinStatus.ALREADY_SIGNED
    assert result.is_success
    assert tg.marked_read_chats == ["lilyembybot"]


async def test_lily_unknown_reply_never_fakes_success() -> None:
    def on_send(client: FakeTelegramClient, _text: str, _sent_id: int) -> None:
        client.push_bot_message(text="面板", buttons=[[FakeButton("🎯 签到", b"checkin")]])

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


# ==================== 纸片人 ZPR (Web API 双认证通道) ====================


def _zpr_push_checkin_link(token: str = "bind_tok_default"):
    def _on_send(client: FakeTelegramClient, text: str, _sid: int) -> None:
        if text == "/checkin":
            client.push_bot_message(
                text="🎁 今日签到提醒\n👇 请点击下方按钮直达：",
                buttons=[
                    [
                        FakeButton(
                            "🎁 立即前往网页签到",
                            callback_data=None,
                            url=f"https://zpr-emby-bot.9521732.xyz/bind?token={token}&redirect=%2Fdashboard",
                        )
                    ]
                ],
            )

    return _on_send


async def test_zpr_default_bind_checkin_success_with_emby_account() -> None:
    def http_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert "Mozilla/5.0" in request.headers.get("User-Agent", "")
        assert request.headers.get("Origin") == "https://zpr-emby-bot.9521732.xyz"
        if path == "/api/v1/auth/telegram-bind":
            assert request.headers.get("Content-Type") == "application/json"
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["token"] == "bind_tok_moko"
            assert "/bind?token=bind_tok_moko" in request.headers.get("Referer", "")
            return httpx.Response(200, json={"token": "jwt-zpr-1", "user_id": 229})
        assert request.headers["Authorization"] == "Bearer jwt-zpr-1"
        if request.method == "GET":
            assert "content-type" not in {k.lower() for k in request.headers.keys()}
        if path == "/api/v1/economy/check-in/status":
            return httpx.Response(
                200,
                json={"action_date": "2026-12-13", "checked_in": False, "ap_reward": 1, "paper_min": 1, "paper_max": 10},
            )
        if path == "/api/v1/economy/check-in":
            return httpx.Response(
                200,
                json={
                    "ap_balance": 14,
                    "ap_granted": 1,
                    "ap_reason": None,
                    "ap_reward": 1,
                    "paper_balance": 605,
                    "paper_reward": 6,
                    "streak_days": 67,
                    "streak_rewards": [{"prize_type": "PAPER", "amount": 100}],
                    "transaction_id": "tx_***",
                },
            )
        if path == "/api/v1/emby/me":
            return httpx.Response(
                200,
                json={"is_bound": True, "status": "ACTIVE", "is_banned": False, "is_admin_disabled": False, "archived_at": None},
            )
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(
        web_app_init_data="query_id=should_not_be_used",
        on_send=_zpr_push_checkin_link("bind_tok_moko"),
    )
    cfg = TelegramServiceConfig(name="纸片人 Emby", handler="zpr", bot_username="zpr_emby_bot")

    result = await ZprHandler(
        tg.open_bot_session("zpr_emby_bot", 2), cfg, "moko", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 6
    assert result.total_points == 605
    assert result.points_unit == "纸币"
    assert result.extra_info == {"活力值": "14/14 (+1)", "连签": "67天", "里程碑": "已领 1 项奖励"}
    assert tg.sent_texts == ["/checkin"]  # 默认优先走 /checkin 链接登录，与手动签到一致
    assert tg.marked_read_chats == ["zpr_emby_bot"]


async def test_zpr_checkin_success_without_emby_account_real_sample() -> None:
    def http_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/auth/telegram-bind":
            return httpx.Response(200, json={"token": "jwt-zpr-2", "user_id": 480})
        if path == "/api/v1/economy/check-in/status":
            return httpx.Response(200, json={"action_date": "2026-12-13", "checked_in": False})
        if path == "/api/v1/economy/check-in":
            return httpx.Response(
                200,
                json={
                    "ap_balance": 14,
                    "ap_granted": 0,
                    "ap_reason": None,
                    "ap_reward": 0,
                    "paper_balance": 20,
                    "paper_reward": 0,
                    "streak_days": 1,
                    "streak_rewards": [],
                    "transaction_id": None,
                },
            )
        if path == "/api/v1/emby/me":
            return httpx.Response(200, json={"is_bound": False, "status": None})
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(on_send=_zpr_push_checkin_link("bind_tok_2"))
    cfg = TelegramServiceConfig(name="纸片人 Emby", handler="zpr", bot_username="zpr_emby_bot")

    result = await ZprHandler(
        tg.open_bot_session("zpr_emby_bot", 2), cfg, "彳亍", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 0
    assert result.total_points == 20
    assert result.extra_info == {"活力值": "14/14", "连签": "1天", "Emby": "未开通"}


async def test_zpr_already_signed_enriches_wallet_streak_and_dormant_warning() -> None:
    def http_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/auth/telegram-bind":
            return httpx.Response(200, json={"token": "jwt-zpr-3"})
        if path == "/api/v1/economy/check-in/status":
            return httpx.Response(200, json={"action_date": "2026-12-13", "checked_in": True, "today_ap_reward": 1})
        if path == "/api/v1/wallets/me":
            return httpx.Response(200, json={"ap_balance": 0, "paper_balance": 599})
        if path == "/api/v1/economy/check-in/streak-status":
            return httpx.Response(200, json={"streak_days": 66, "makeup_cards_available": 6})
        if path == "/api/v1/emby/me":
            return httpx.Response(200, json={"is_bound": True, "status": "DORMANT"})
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(on_send=_zpr_push_checkin_link("bind_tok_3"))
    cfg = TelegramServiceConfig(name="纸片人 Emby", handler="zpr", bot_username="zpr_emby_bot")

    result = await ZprHandler(
        tg.open_bot_session("zpr_emby_bot", 2), cfg, "moko", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.ALREADY_SIGNED
    assert result.total_points == 599
    assert result.extra_info == {"活力值": "0/14", "连签": "66天", "Emby": "欠费停机(需续命)"}


async def test_zpr_fallback_to_tma_when_checkin_has_no_url_and_400_already_checked_in() -> None:
    # 模拟 /checkin 回复缺少链接按钮 -> auto 模式自动降级到 TMA 静默登录
    def on_send_no_btn(client: FakeTelegramClient, text: str, _sid: int) -> None:
        if text == "/checkin":
            client.push_bot_message(text="系统繁忙，请直接打开控制台")

    def http_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/auth/telegram-tma-login":
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["init_data"] == "query_id=tma_fallback&hash=ok"
            return httpx.Response(200, json={"token": "jwt-from-tma", "user_id": 480})
        if path == "/api/v1/economy/check-in/status":
            return httpx.Response(200, json={"checked_in": False})
        if path == "/api/v1/economy/check-in":
            return httpx.Response(
                400,
                json={"error": {"code": "ALREADY_CHECKED_IN", "message": "Already checked in today"}},
            )
        if path == "/api/v1/wallets/me":
            return httpx.Response(200, json={"ap_balance": 13, "paper_balance": 599})
        # 模拟后续补查 500 故障 -> 必须静默降级不影响主结果
        return httpx.Response(500, json={"error": {"code": "SYSTEM_ERROR"}})

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg = FakeTelegramClient(web_app_init_data="query_id=tma_fallback&hash=ok", on_send=on_send_no_btn)
    cfg = TelegramServiceConfig(name="纸片人 Emby", handler="zpr", bot_username="zpr_emby_bot")

    result = await ZprHandler(
        tg.open_bot_session("zpr_emby_bot", 2), cfg, "彳亍", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.ALREADY_SIGNED
    assert result.total_points == 599
    assert result.extra_info == {"活力值": "13/14"}
    assert tg.sent_texts == ["/checkin"]
    assert tg.marked_read_chats == ["zpr_emby_bot"]


async def test_zpr_business_failure_and_unknown_never_fake_success() -> None:
    # 1. 业务错误 WEB_NOT_ACTIVATED -> FAILED
    def http_not_activated(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/telegram-bind":
            return httpx.Response(200, json={"token": "jwt-4"})
        if request.url.path == "/api/v1/economy/check-in/status":
            return httpx.Response(200, json={"checked_in": False})
        return httpx.Response(403, json={"error": {"code": "WEB_NOT_ACTIVATED", "message": "not active"}})

    http1 = RetryAsyncClient(timeout=5, max_retries=0)
    http1._client = httpx.AsyncClient(transport=httpx.MockTransport(http_not_activated))
    tg1 = FakeTelegramClient(on_send=_zpr_push_checkin_link("bind_tok_4"))
    cfg = TelegramServiceConfig(name="纸片人 Emby", handler="zpr", bot_username="zpr_emby_bot")

    res_fail = await ZprHandler(
        tg1.open_bot_session("zpr_emby_bot", 2), cfg, "moko", http_client=http1, timeout=2
    ).run()
    await http1.aclose()
    assert res_fail.status == CheckinStatus.FAILED
    assert "尚未激活" in (res_fail.error or "")

    # 2. HTTP 200 但响应结构未知 -> 必须返回 UNKNOWN 绝不假成功
    def http_unknown(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/telegram-bind":
            return httpx.Response(200, json={"token": "jwt-5"})
        if request.url.path == "/api/v1/economy/check-in/status":
            return httpx.Response(200, json={"checked_in": False})
        return httpx.Response(200, json={"unexpected": True})

    http2 = RetryAsyncClient(timeout=5, max_retries=0)
    http2._client = httpx.AsyncClient(transport=httpx.MockTransport(http_unknown))
    tg2 = FakeTelegramClient(on_send=_zpr_push_checkin_link("bind_tok_5"))
    res_unknown = await ZprHandler(
        tg2.open_bot_session("zpr_emby_bot", 2), cfg, "moko", http_client=http2, timeout=2
    ).run()
    await http2.aclose()
    assert res_unknown.status == CheckinStatus.UNKNOWN
    assert not res_unknown.is_success


async def test_zpr_strict_bind_mode_and_tma_only_mode() -> None:
    tma_called = False

    def on_send_non_bind_link(client: FakeTelegramClient, text: str, _sid: int) -> None:
        if text == "/checkin":
            # 只有非 /bind 路径按钮（即使带 token 参数也必须忽略）
            client.push_bot_message(
                text="公告",
                buttons=[[FakeButton("频道", callback_data=None, url="https://t.me/channel?token=fake")]],
            )

    def http_handler(request: httpx.Request) -> httpx.Response:
        nonlocal tma_called
        if request.url.path == "/api/v1/auth/telegram-tma-login":
            tma_called = True
            return httpx.Response(200, json={"token": "jwt-tma"})
        if request.url.path == "/api/v1/economy/check-in/status":
            return httpx.Response(200, json={"checked_in": True})
        if request.url.path == "/api/v1/wallets/me":
            return httpx.Response(200, json={"ap_balance": 14, "paper_balance": 88})
        return httpx.Response(404)

    # 1. auth_mode="bind" 严格模式：/checkin 无合法 /bind 链接时绝不降级 TMA
    http1 = RetryAsyncClient(timeout=5, max_retries=0)
    http1._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg1 = FakeTelegramClient(web_app_init_data="query_id=must_not_use", on_send=on_send_non_bind_link)
    cfg_bind = TelegramServiceConfig(
        name="纸片人 Emby",
        handler="zpr",
        bot_username="zpr_emby_bot",
        options={"auth_mode": "bind"},
    )
    res_bind = await ZprHandler(
        tg1.open_bot_session("zpr_emby_bot", 2), cfg_bind, "moko", http_client=http1, timeout=2
    ).run()
    await http1.aclose()
    assert res_bind.status == CheckinStatus.ERROR
    assert not tma_called

    # 2. auth_mode="tma" 模式：直接走 TMA 且绝不发送 /checkin
    http2 = RetryAsyncClient(timeout=5, max_retries=0)
    http2._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg2 = FakeTelegramClient(web_app_init_data="query_id=tma_only")
    cfg_tma = TelegramServiceConfig(
        name="纸片人 Emby",
        handler="zpr",
        bot_username="zpr_emby_bot",
        options={"auth_mode": "tma", "enrich_info": False},
    )
    res_tma = await ZprHandler(
        tg2.open_bot_session("zpr_emby_bot", 2), cfg_tma, "moko", http_client=http2, timeout=2
    ).run()
    await http2.aclose()
    assert res_tma.status == CheckinStatus.ALREADY_SIGNED
    assert res_tma.total_points == 88
    assert tma_called
    assert tg2.sent_texts == []


async def test_zpr_timeout_branches_return_timeout_status() -> None:
    cfg_bind = TelegramServiceConfig(
        name="纸片人 Emby",
        handler="zpr",
        bot_username="zpr_emby_bot",
        options={"auth_mode": "bind"},
    )

    # 1. /checkin 等待机器人回复超时 -> TIMEOUT
    tg_silent = FakeTelegramClient()
    res_bot_timeout = await ZprHandler(
        tg_silent.open_bot_session("zpr_emby_bot", 1), cfg_bind, "moko", timeout=1
    ).run()
    assert res_bot_timeout.status == CheckinStatus.TIMEOUT
    assert "超时" in (res_bot_timeout.error or "")

    # 2. /auth/telegram-bind HTTP 超时 -> TIMEOUT 且错误信息为中文
    def http_auth_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    http_auth = RetryAsyncClient(timeout=5, max_retries=0)
    http_auth._client = httpx.AsyncClient(transport=httpx.MockTransport(http_auth_timeout))
    tg_auth = FakeTelegramClient(on_send=_zpr_push_checkin_link("tok_timeout"))
    res_auth_timeout = await ZprHandler(
        tg_auth.open_bot_session("zpr_emby_bot", 2), cfg_bind, "moko", http_client=http_auth, timeout=2
    ).run()
    await http_auth.aclose()
    assert res_auth_timeout.status == CheckinStatus.TIMEOUT
    assert "超时" in (res_auth_timeout.error or "")

    # 3. POST /economy/check-in HTTP 超时 -> TIMEOUT
    def http_checkin_timeout(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/telegram-bind":
            return httpx.Response(200, json={"token": "jwt-ok"})
        if request.url.path == "/api/v1/economy/check-in/status":
            return httpx.Response(200, json={"checked_in": False})
        raise httpx.ReadTimeout("checkin timed out", request=request)

    http_chk = RetryAsyncClient(timeout=5, max_retries=0)
    http_chk._client = httpx.AsyncClient(transport=httpx.MockTransport(http_checkin_timeout))
    tg_chk = FakeTelegramClient(on_send=_zpr_push_checkin_link("tok_chk_timeout"))
    res_chk_timeout = await ZprHandler(
        tg_chk.open_bot_session("zpr_emby_bot", 2), cfg_bind, "moko", http_client=http_chk, timeout=2
    ).run()
    await http_chk.aclose()
    assert res_chk_timeout.status == CheckinStatus.TIMEOUT
    assert "超时" in (res_chk_timeout.error or "")


async def test_zpr_fatal_auth_error_stops_without_tma_fallback() -> None:
    tma_called = False

    def http_banned(request: httpx.Request) -> httpx.Response:
        nonlocal tma_called
        if request.url.path == "/api/v1/auth/telegram-tma-login":
            tma_called = True
        return httpx.Response(403, json={"error": {"code": "AUTH_FORBIDDEN", "message": "forbidden"}})

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_banned))
    tg = FakeTelegramClient(web_app_init_data="query_id=should_skip", on_send=_zpr_push_checkin_link("tok_ban"))
    cfg = TelegramServiceConfig(name="纸片人 Emby", handler="zpr", bot_username="zpr_emby_bot")

    result = await ZprHandler(
        tg.open_bot_session("zpr_emby_bot", 2), cfg, "moko", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.FAILED
    assert "无权访问" in (result.error or "")
    assert not tma_called


async def test_zpr_ap_reason_emby_archived_and_enrich_disabled() -> None:
    called_paths: list[str] = []

    def http_handler(request: httpx.Request) -> httpx.Response:
        called_paths.append(request.url.path)
        if request.url.path == "/api/v1/auth/telegram-bind":
            return httpx.Response(200, json={"token": "jwt-arch"})
        if request.url.path == "/api/v1/economy/check-in/status":
            return httpx.Response(200, json={"checked_in": False})
        if request.url.path == "/api/v1/economy/check-in":
            return httpx.Response(
                200,
                json={
                    "ap_balance": 5,
                    "ap_granted": 0,
                    "ap_reason": "AP_PAUSED_ARCHIVED",
                    "paper_balance": 120,
                    "paper_reward": 3,
                    "streak_days": 5,
                    "streak_rewards": [],
                },
            )
        if request.url.path == "/api/v1/emby/me":
            return httpx.Response(200, json={"is_bound": True, "archived_at": "2026-12-01T00:00:00"})
        return httpx.Response(404)

    # 1. 开启补查：展示 AP_PAUSED_ARCHIVED 提示 + 已封存告警
    http1 = RetryAsyncClient(timeout=5, max_retries=0)
    http1._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg1 = FakeTelegramClient(on_send=_zpr_push_checkin_link("tok_arch"))
    cfg1 = TelegramServiceConfig(name="纸片人 Emby", handler="zpr", bot_username="zpr_emby_bot")
    res1 = await ZprHandler(
        tg1.open_bot_session("zpr_emby_bot", 2), cfg1, "moko", http_client=http1, timeout=2
    ).run()
    await http1.aclose()
    assert res1.status == CheckinStatus.SUCCESS
    assert res1.extra_info["提示"] == "活力值因封存暂停发放"
    assert res1.extra_info["Emby"] == "已封存"

    # 2. 关闭 enrich_info：跳过 /emby/me 与 /streak-status 额外查询
    called_paths.clear()
    http2 = RetryAsyncClient(timeout=5, max_retries=0)
    http2._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    tg2 = FakeTelegramClient(on_send=_zpr_push_checkin_link("tok_no_enrich"))
    cfg2 = TelegramServiceConfig(
        name="纸片人 Emby",
        handler="zpr",
        bot_username="zpr_emby_bot",
        options={"enrich_info": False},
    )
    res2 = await ZprHandler(
        tg2.open_bot_session("zpr_emby_bot", 2), cfg2, "moko", http_client=http2, timeout=2
    ).run()
    await http2.aclose()
    assert res2.status == CheckinStatus.SUCCESS
    assert "/api/v1/emby/me" not in called_paths
    assert "/api/v1/economy/check-in/streak-status" not in called_paths


async def test_zpr_502_html_gateway_error_returns_error() -> None:
    def http_502(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/telegram-bind":
            return httpx.Response(200, json={"token": "jwt-502"})
        if request.url.path == "/api/v1/economy/check-in/status":
            return httpx.Response(200, json={"checked_in": False})
        return httpx.Response(502, text="<html><body>502 Bad Gateway</body></html>")

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_502))
    tg = FakeTelegramClient(on_send=_zpr_push_checkin_link("tok_502"))
    cfg = TelegramServiceConfig(name="纸片人 Emby", handler="zpr", bot_username="zpr_emby_bot")

    result = await ZprHandler(
        tg.open_bot_session("zpr_emby_bot", 2), cfg, "moko", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.ERROR
    assert "HTTP 502" in (result.error or "")
