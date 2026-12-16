"""活跃 Telegram 签到服务（Lily、ZDZ、Peach、Nebula、ZPR、ZZM）完整状态机测试。"""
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
from autosignin.services.telegram.zzm import ZzmHandler, solve_math_expression

from .conftest import (
    FakeButton,
    FakeMedia,
    FakeMessage,
    FakeTelegramClient,
    FakeVisionRecognizer,
    FakeWebApp,
)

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


# ==================== Peach (CaptchaTextFlow + 可选账号信息补查) ====================

PEACH_PANEL_BUTTONS = [
    [FakeButton("🍉 追番表", b"anime_list")],
    [
        FakeButton("🔱账号", b"account"),
        FakeButton("  🔖兑换中心", b"redeem_menu"),
        FakeButton("🕹️签到", b"checkin"),
    ],
    [
        FakeButton("💡服务器", b"server_info"),
        FakeButton("🛠️帮助", b"help_mention"),
        FakeButton("❌ 关闭", b"close"),
    ],
]

PEACH_ACCOUNT_INFO_SAMPLE = (
    "【个人信息查询】\n\n"
    "当前时间：2026-12-14  00:24\n"
    "Emby用户名： ***\n"
    "初始密码： ***\n\n"
    "Emby最近登录时间：2026-11-12 16:28:06\n"
    "Emby最近活动时间：2026-12-13 08:18:45\n"
    "Emby最近观看时间:  2026-12-07 09:16:42\n\n"
    "账户状态： 🟢 正常\n\n\n"
    "⚡线路一二自测，不行就挂代理！"
)


async def test_peach_captcha_retry_then_success() -> None:
    attempt = 0

    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            client.push_bot_message(
                text="🍉欢迎使用 Peach Bot!\n\n📠请在下方选择您要使用的功能!\n\n⚡️有任何问题请先看帮助",
                buttons=PEACH_PANEL_BUTTONS,
            )
        elif text == "CE7Y":
            client.push_bot_message(text="验证码错误!")
        elif text == "DDE9":
            client.push_bot_message(text="🎉 签到成功，获得了 17积分\n💰总积分：5988")

    def on_click(client: FakeTelegramClient, msg_id: int, data: bytes) -> None:
        nonlocal attempt
        assert data == b"checkin"
        attempt += 1
        # 2026-12-14 实测：未签到时删除原面板并发送 500x150 验证码图片
        client.delete_message(msg_id)
        client.push_bot_message(caption="请输入验证码(不区分大小写):", photo=FakeMedia(FAKE_PNG))
        return None

    tg = FakeTelegramClient(on_send=on_send, on_click=on_click)
    vision = FakeVisionRecognizer(["ce-7y", "dd e9"])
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
    assert result.points_earned == 17
    assert result.total_points == 5988
    assert result.points_unit == "积分"
    assert attempt == 2
    assert tg.marked_read_chats == ["peach_emby_bot"]


async def test_peach_already_signed_via_panel_edit() -> None:
    def on_send(client: FakeTelegramClient, _text: str, _sent_id: int) -> None:
        client.push_bot_message(
            text="🍉欢迎使用 Peach Bot!",
            buttons=PEACH_PANEL_BUTTONS,
        )

    def on_click(client: FakeTelegramClient, msg_id: int, _data: bytes) -> None:
        # 2026-12-14 实测：已签到时原地编辑面板并保留全部按钮
        client.edit_bot_message(
            msg_id,
            text="您今天已经签到过了\n💰 当前积分:5988\n🪙 当前Peach币:0",
            buttons=PEACH_PANEL_BUTTONS,
        )
        return None

    tg = FakeTelegramClient(on_send=on_send, on_click=on_click)
    vision = FakeVisionRecognizer([])
    cfg = TelegramServiceConfig(name="Peach", handler="peach", bot_username="peach_emby_bot")
    result = await PeachHandler(
        tg.open_bot_session("peach_emby_bot", 2), cfg, "主账号", vision=vision, timeout=2
    ).run()

    assert result.status == CheckinStatus.ALREADY_SIGNED
    assert result.total_points == 5988
    assert result.extra_info == {"Peach币": "0"}
    # 默认不执行耗时的 🔱账号 -> 👑账号信息 补查
    assert [cb for _mid, cb in tg.clicked_callbacks] == [b"checkin"]


async def test_peach_recovers_stale_captcha_session_and_rechecks_wrong_length() -> None:
    start_calls = 0

    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        nonlocal start_calls
        if text == "/start":
            start_calls += 1
            if start_calls == 1:
                # 2026-12-11 历史实测：残留验证码等待态收到 /start 会回“验证码错误!”并退出等待态
                client.push_bot_message(text="验证码错误!")
            else:
                client.push_bot_message(text="🍉欢迎使用 Peach Bot!", buttons=PEACH_PANEL_BUTTONS)
        elif text == "DDE9":
            client.push_bot_message(text="🎉 签到成功，获得了 13积分\n💰总积分：5941")

    def on_click(client: FakeTelegramClient, msg_id: int, _data: bytes) -> None:
        client.delete_message(msg_id)
        client.push_bot_message(caption="请输入验证码(不区分大小写):", photo=FakeMedia(FAKE_PNG))
        return None

    tg = FakeTelegramClient(on_send=on_send, on_click=on_click)
    # AI 首次返回 3 位非预期长度，触发同图纠偏复认后得到 4 位 DDE9
    vision = FakeVisionRecognizer(["G7Y", "DDe9"])
    cfg = TelegramServiceConfig(
        name="Peach",
        handler="peach",
        bot_username="peach_emby_bot",
        options={"max_retries": 1},
    )
    handler = PeachHandler(
        tg.open_bot_session("peach_emby_bot", 2), cfg, "moko", vision=vision, timeout=2
    )
    handler.retry_delay = 0.01

    result = await handler.run()
    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 13
    assert result.total_points == 5941
    # 确认没有把 3 位错误结果发给机器人，且二次调用 AI 携带了长度纠偏提示
    assert tg.sent_texts == ["/start", "/start", "DDE9"]
    assert len(vision.calls) == 2
    assert "严格恰好包含 4 个字符" in vision.calls[1][1]


async def test_peach_unknown_and_failed_classification() -> None:
    # 1. 未知回复绝不假成功
    def on_send_unknown(client: FakeTelegramClient, text: str, _sid: int) -> None:
        if text == "/start":
            client.push_bot_message(text="面板", buttons=PEACH_PANEL_BUTTONS)
        else:
            client.push_bot_message(text="系统升级维护中，请稍后再试")

    def on_click_captcha(client: FakeTelegramClient, msg_id: int, _d: bytes) -> None:
        client.delete_message(msg_id)
        client.push_bot_message(caption="请输入验证码(不区分大小写):", photo=FakeMedia(FAKE_PNG))
        return None

    tg_unknown = FakeTelegramClient(on_send=on_send_unknown, on_click=on_click_captcha)
    cfg = TelegramServiceConfig(name="Peach", handler="peach", bot_username="peach_emby_bot")
    res_unknown = await PeachHandler(
        tg_unknown.open_bot_session("peach_emby_bot", 2),
        cfg,
        "moko",
        vision=FakeVisionRecognizer(["GD6X"]),
        timeout=2,
    ).run()
    assert res_unknown.status == CheckinStatus.UNKNOWN
    assert not res_unknown.is_success

    # 2. 封禁/未注册明确归类为 FAILED 并提取精确错误原因
    tg_banned = FakeTelegramClient(
        on_send=lambda c, _t, _sid: c.push_bot_message(text="面板", buttons=PEACH_PANEL_BUTTONS),
        on_click=lambda c, mid, _d: (c.edit_bot_message(mid, text="您的账号已封禁，无法签到"), None)[1],
    )
    res_banned = await PeachHandler(
        tg_banned.open_bot_session("peach_emby_bot", 2),
        cfg,
        "moko",
        vision=FakeVisionRecognizer([]),
        timeout=2,
    ).run()
    assert res_banned.status == CheckinStatus.FAILED
    assert res_banned.error == "账号已封禁"


async def test_peach_optional_enrich_info_and_graceful_degrade() -> None:
    abnormal_account_info = PEACH_ACCOUNT_INFO_SAMPLE.replace("账户状态： 🟢 正常", "账户状态： 🔴 已封禁")

    def on_send(client: FakeTelegramClient, text: str, _sid: int) -> None:
        if text == "/start":
            client.push_bot_message(text="🍉欢迎使用 Peach Bot!", buttons=PEACH_PANEL_BUTTONS)

    def on_click(client: FakeTelegramClient, msg_id: int, data: bytes) -> None:
        if data == b"checkin":
            client.edit_bot_message(
                msg_id,
                text="您今天已经签到过了\n💰 当前积分:5988\n🪙 当前Peach币:2",
                buttons=PEACH_PANEL_BUTTONS,
            )
        elif data == b"account":
            client.edit_bot_message(
                msg_id,
                text="💖【账号管理中心】",
                buttons=[
                    [FakeButton("👑账号信息", b"get_my_info"), FakeButton("↩返回", b"go_back")],
                ],
            )
        elif data == b"get_my_info":
            client.edit_bot_message(
                msg_id,
                text=abnormal_account_info,
                buttons=[[FakeButton("❌关闭", b"close")]],
            )
        return None

    # 1. 开启 enrich_info: 重复签到直接复用当前面板导航 🔱账号 -> 👑账号信息（无需重发 /start）
    tg = FakeTelegramClient(on_send=on_send, on_click=on_click)
    cfg_on = TelegramServiceConfig(
        name="Peach",
        handler="peach",
        bot_username="peach_emby_bot",
        options={"enrich_info": "true"},
    )
    res = await PeachHandler(
        tg.open_bot_session("peach_emby_bot", 2),
        cfg_on,
        "moko",
        vision=FakeVisionRecognizer([]),
        timeout=2,
    ).run()
    assert res.status == CheckinStatus.ALREADY_SIGNED
    assert res.total_points == 5988
    assert res.extra_info == {"Peach币": "2", "最近观看": "2026-12-07", "状态": "已封禁"}
    assert tg.sent_texts == ["/start"]  # 复用了原面板，未重复发送 /start
    assert [cb for _mid, cb in tg.clicked_callbacks] == [b"checkin", b"account", b"get_my_info"]

    # 2. 补查阶段抛出异常时必须静默降级，绝不覆盖主签到成功结果
    def on_click_fail_enrich(client: FakeTelegramClient, msg_id: int, data: bytes) -> None:
        if data == b"checkin":
            client.edit_bot_message(
                msg_id,
                text="您今天已经签到过了\n💰 当前积分:5988\n🪙 当前Peach币:0",
                buttons=PEACH_PANEL_BUTTONS,
            )
            return None
        raise RuntimeError("模拟账号信息接口异常")

    tg_err = FakeTelegramClient(on_send=on_send, on_click=on_click_fail_enrich)
    res_degraded = await PeachHandler(
        tg_err.open_bot_session("peach_emby_bot", 2),
        cfg_on,
        "moko",
        vision=FakeVisionRecognizer([]),
        timeout=2,
    ).run()
    assert res_degraded.status == CheckinStatus.ALREADY_SIGNED
    assert res_degraded.total_points == 5988
    assert res_degraded.extra_info == {"Peach币": "0"}
    assert tg_err.marked_read_chats == ["peach_emby_bot"]


async def test_peach_photo_terminal_reply_not_treated_as_captcha_and_expired_error_preserved() -> None:
    # 1. 点击签到后机器人发来带封面图（photo）的业务终态新消息 -> 绝不可误当成验证码调用 AI
    def on_send_panel(client: FakeTelegramClient, _t: str, _sid: int) -> None:
        client.push_bot_message(text="🍉欢迎使用 Peach Bot!", buttons=PEACH_PANEL_BUTTONS)

    def on_click_photo_banned(client: FakeTelegramClient, msg_id: int, _d: bytes) -> None:
        client.delete_message(msg_id)
        client.push_bot_message(
            caption="您的账号已封禁，无法签到",
            photo=FakeMedia(FAKE_PNG),
        )
        return None

    tg_photo_banned = FakeTelegramClient(on_send=on_send_panel, on_click=on_click_photo_banned)
    vision_unused = FakeVisionRecognizer(["SHOULD_NOT_CALL"])
    cfg = TelegramServiceConfig(name="Peach", handler="peach", bot_username="peach_emby_bot")
    res_banned = await PeachHandler(
        tg_photo_banned.open_bot_session("peach_emby_bot", 2),
        cfg,
        "moko",
        vision=vision_unused,
        timeout=2,
    ).run()
    assert res_banned.status == CheckinStatus.FAILED
    assert res_banned.error == "账号已封禁"
    assert vision_unused.calls == []

    # 1b. 点击签到后机器人发来带封面图的未知维护新消息 -> 返回 UNKNOWN 且绝不误送 AI
    def on_click_photo_unknown(client: FakeTelegramClient, msg_id: int, _d: bytes) -> None:
        client.delete_message(msg_id)
        client.push_bot_message(
            caption="系统临时维护中，请稍后再试",
            photo=FakeMedia(FAKE_PNG),
        )
        return None

    tg_photo_unknown = FakeTelegramClient(on_send=on_send_panel, on_click=on_click_photo_unknown)
    vision_unused2 = FakeVisionRecognizer(["SHOULD_NOT_CALL"])
    res_photo_unknown = await PeachHandler(
        tg_photo_unknown.open_bot_session("peach_emby_bot", 2),
        cfg,
        "moko",
        vision=vision_unused2,
        timeout=2,
    ).run()
    assert res_photo_unknown.status == CheckinStatus.UNKNOWN
    assert "系统临时维护中" in res_photo_unknown.message
    assert vision_unused2.calls == []

    # 2. 验证码超时/过期耗尽重试后，保留真实错误文案而非笼统写死“验证码错误”
    def on_send_expired(client: FakeTelegramClient, text: str, _sid: int) -> None:
        if text == "/start":
            client.push_bot_message(text="面板", buttons=PEACH_PANEL_BUTTONS)
        else:
            client.push_bot_message(caption="验证码已过期，请重新签到", photo=FakeMedia(FAKE_PNG))

    def on_click_captcha(client: FakeTelegramClient, msg_id: int, _d: bytes) -> None:
        client.delete_message(msg_id)
        client.push_bot_message(caption="请输入验证码(不区分大小写):", photo=FakeMedia(FAKE_PNG))
        return None

    tg_exp = FakeTelegramClient(on_send=on_send_expired, on_click=on_click_captcha)
    cfg_once = TelegramServiceConfig(
        name="Peach",
        handler="peach",
        bot_username="peach_emby_bot",
        options={"max_retries": 1},
    )
    res_exp = await PeachHandler(
        tg_exp.open_bot_session("peach_emby_bot", 2),
        cfg_once,
        "moko",
        vision=FakeVisionRecognizer(["GD6X"]),
        timeout=2,
    ).run()
    assert res_exp.status == CheckinStatus.FAILED
    assert res_exp.error == "验证码已过期，请重新签到"

    # 3. 直接调用 post_checkin_enrich（未经 checkin()）无 AttributeError，可自动重开面板补查
    def on_click_account(client: FakeTelegramClient, msg_id: int, data: bytes) -> None:
        if data == b"account":
            client.edit_bot_message(
                msg_id,
                text="💖【账号管理中心】",
                buttons=[[FakeButton("👑账号信息", b"get_my_info")]],
            )
        elif data == b"get_my_info":
            client.edit_bot_message(msg_id, text=PEACH_ACCOUNT_INFO_SAMPLE)
        return None

    tg_direct = FakeTelegramClient(on_send=on_send_panel, on_click=on_click_account)
    cfg_enrich = TelegramServiceConfig(
        name="Peach",
        handler="peach",
        bot_username="peach_emby_bot",
        options={"enrich_info": True},
    )
    handler = PeachHandler(
        tg_direct.open_bot_session("peach_emby_bot", 2),
        cfg_enrich,
        "moko",
        vision=FakeVisionRecognizer([]),
        timeout=2,
    )
    enriched = await handler.post_checkin_enrich(handler.success(points_earned=10, total_points=6000))
    assert enriched.extra_info == {"最近观看": "2026-12-07"}


# ==================== Nebula (MiniAppApiFlow) ====================

NEBULA_INFO_REAL_SAMPLE = {
    "telegram_id": "***",
    "emby_id": "***",
    "has_emby_account": True,
    "can_recover_emby": False,
    "password": "***",
    "balance": 407,
    "has_plan": True,
    "expire_time": "2027-12-15T13:04:36Z",
    "has_check_in": True,
    "disabled": False,
    "next_check_in": "2026-12-14T00:00:00Z",
    "is_admin": False,
    "is_vip": False,
    "last_play_history": {
        "title": "***",
        "play_time": "2026-12-02T00:50:24Z",
    },
}


async def test_nebula_miniapp_checkin_success_and_refresh_fallback() -> None:
    from datetime import datetime, timezone
    from autosignin.services.telegram.nebula import (
        _format_local_datetime,
        _is_already_checked_in,
        _parse_utc_datetime,
    )

    # 0. 验证 Go RFC3339Nano 8~9 位小数时间兼容（Python 3.10+）与时钟漂移容差
    nano_dt = _parse_utc_datetime("2026-12-14T09:44:09.44685272Z")
    assert nano_dt == datetime(2026, 12, 14, 9, 44, 9, 446852, tzinfo=timezone.utc)
    # 缺失 has_check_in 时，若 next_check_in 仅比本地快 2 秒（时钟漂移），不得误判为已签到
    assert not _is_already_checked_in(
        {"next_check_in": "2026-12-14T09:44:09.44685272Z"},
        now_utc=datetime(2026, 12, 14, 9, 44, 7, tzinfo=timezone.utc),
    )

    # 1. 标准成功（使用 2026-12-14 现网实测未签到 -> 签到成功 -> 回查同步脱敏样本）
    info_calls = 0

    def http_handler(request: httpx.Request) -> httpx.Response:
        nonlocal info_calls
        if request.url.path == "/api/v1/guest/config":
            assert "x-initdata" not in {k.lower() for k in request.headers.keys()}
            return httpx.Response(200, json={"code": 200, "message": "Success", "data": {"enable_checkin": "true"}})
        assert request.headers["X-InitData"] == "query_id=1&hash=ok"
        if request.url.path == "/api/v1/tg/info":
            info_calls += 1
            if info_calls == 1:
                return httpx.Response(
                    200,
                    json={
                        "code": 200,
                        "message": "Success",
                        "data": {
                            **NEBULA_INFO_REAL_SAMPLE,
                            "has_check_in": False,
                            "balance": 407,
                            "next_check_in": "2026-12-14T09:44:09.44685272Z",
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "message": "Success",
                    "data": {
                        **NEBULA_INFO_REAL_SAMPLE,
                        "has_check_in": True,
                        "balance": 409,
                        "next_check_in": "2026-12-15T00:00:00Z",
                    },
                },
            )
        if request.url.path == "/api/v1/tg/checkin":
            return httpx.Response(200, json={"code": 200, "message": "Success", "data": {"coin": 2}})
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
    assert result.points_earned == 2
    assert result.total_points == 409
    assert result.points_unit == "牛币"
    assert result.extra_info["下次签到"] == _format_local_datetime("2026-12-15T00:00:00Z")
    assert result.extra_info["到期"] == _format_local_datetime("2027-12-15T13:04:36Z")
    assert "状态" not in result.extra_info

    # 2. 签到成功但后置刷新 /api/v1/tg/info 失败 -> 必须静默降级保持 SUCCESS，且不误报签到前旧余额
    refresh_calls = 0

    def http_refresh_fail(request: httpx.Request) -> httpx.Response:
        nonlocal refresh_calls
        if request.url.path == "/api/v1/guest/config":
            return httpx.Response(503)  # 全站配置接口临时故障不阻断签到
        if request.url.path == "/api/v1/tg/info":
            refresh_calls += 1
            if refresh_calls == 1:
                return httpx.Response(
                    200,
                    json={"code": 200, "data": {**NEBULA_INFO_REAL_SAMPLE, "has_check_in": False, "balance": 100}},
                )
            return httpx.Response(502)
        if request.url.path == "/api/v1/tg/checkin":
            return httpx.Response(200, json={"code": 200, "message": "Success", "data": {"coin": 6}})
        return httpx.Response(404)

    http2 = RetryAsyncClient(timeout=5, max_retries=0)
    http2._client = httpx.AsyncClient(transport=httpx.MockTransport(http_refresh_fail))
    res_degraded = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "主账号",
        http_client=http2,
        timeout=2,
    ).run()
    await http2.aclose()

    assert res_degraded.status == CheckinStatus.SUCCESS
    assert res_degraded.points_earned == 6
    assert res_degraded.total_points is None
    assert "下次签到" not in res_degraded.extra_info
    assert res_degraded.extra_info["到期"] == _format_local_datetime("2027-12-15T13:04:36Z")


async def test_nebula_already_signed_and_account_status_variants() -> None:
    from autosignin.services.telegram.nebula import _format_local_datetime

    # 1. 使用 2026-12-14 现网脱敏样本验证已签到 + UTC 转本地时间 + 到期提取
    def http_real_sample(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200, "message": "Success", "data": NEBULA_INFO_REAL_SAMPLE})

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_real_sample))
    tg = FakeTelegramClient(web_app_init_data="query_id=2")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    result = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "moko",
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.ALREADY_SIGNED
    assert result.total_points == 407
    assert result.extra_info["下次签到"] == _format_local_datetime("2026-12-14T00:00:00Z")
    assert result.extra_info["到期"] == _format_local_datetime("2027-12-15T13:04:36Z")
    assert "状态" not in result.extra_info

    # 2. 缺失 has_check_in 时按未来 next_check_in 判定已签 + 冻结/过期可恢复告警 + 关闭 enrich_info
    abnormal_data = {
        "balance": 88,
        "has_plan": False,
        "has_emby_account": True,
        "can_recover_emby": True,
        "disabled": True,
        "next_check_in": "2099-01-01T00:00:00Z",
    }

    http_abn = RetryAsyncClient(timeout=5, max_retries=0)
    http_abn._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"code": 200, "data": abnormal_data}))
    )
    res_abn = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg,
        "moko",
        http_client=http_abn,
        timeout=2,
    ).run()
    assert res_abn.status == CheckinStatus.ALREADY_SIGNED
    assert res_abn.total_points == 88
    assert res_abn.extra_info["到期"] == "已过期(7天内可恢复)"
    assert res_abn.extra_info["状态"] == "已冻结"

    cfg_no_enrich = TelegramServiceConfig(
        name="Nebula",
        handler="nebula",
        bot_username="Nebula_Account_bot",
        options={"enrich_info": "false"},
    )
    res_plain = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2),
        cfg_no_enrich,
        "moko",
        http_client=http_abn,
        timeout=2,
    ).run()
    await http_abn.aclose()
    assert res_plain.status == CheckinStatus.ALREADY_SIGNED
    assert "到期" not in res_plain.extra_info
    assert "状态" not in res_plain.extra_info
    assert "下次签到" in res_plain.extra_info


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


async def test_nebula_failed_checkin_recheck_guest_config_and_edge_cases() -> None:
    tg = FakeTelegramClient(web_app_init_data="query_id=3")
    cfg = TelegramServiceConfig(name="Nebula", handler="nebula", bot_username="Nebula_Account_bot")

    # 1. 全站配置 enable_checkin="false" -> 提前返回 FAILED，绝不盲发 POST /api/v1/tg/checkin
    post_called = False

    def http_closed(request: httpx.Request) -> httpx.Response:
        nonlocal post_called
        if request.url.path == "/api/v1/tg/info":
            return httpx.Response(200, json={"code": 200, "data": {"has_check_in": False, "balance": 50}})
        if request.url.path == "/api/v1/guest/config":
            return httpx.Response(200, json={"code": 200, "data": {"enable_checkin": "false"}})
        if request.url.path == "/api/v1/tg/checkin":
            post_called = True
        return httpx.Response(404)

    http_c = RetryAsyncClient(timeout=5, max_retries=0)
    http_c._client = httpx.AsyncClient(transport=httpx.MockTransport(http_closed))
    res_closed = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_c, timeout=2
    ).run()
    await http_c.aclose()
    assert res_closed.status == CheckinStatus.FAILED
    assert "暂未开放签到" in (res_closed.error or "")
    assert not post_called

    # 2. 首次查未签 -> POST 返回 500 Failed to check in -> 二次查仍未签 -> 判 FAILED（不假已签）
    def http_real_fail(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/guest/config":
            return httpx.Response(200, json={"code": 200, "data": {"enable_checkin": "true"}})
        if request.url.path == "/api/v1/tg/info":
            return httpx.Response(200, json={"code": 200, "data": {"has_check_in": False, "balance": 50}})
        return httpx.Response(500, json={"code": 500, "message": "Failed to check in", "data": None})

    http_f = RetryAsyncClient(timeout=5, max_retries=0)
    http_f._client = httpx.AsyncClient(transport=httpx.MockTransport(http_real_fail))
    res_fail = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_f, timeout=2
    ).run()
    await http_f.aclose()
    assert res_fail.status == CheckinStatus.FAILED

    # 3. 首次查未签 -> POST 返回 500 Failed to check in -> 二次查确认已签 -> 判 ALREADY_SIGNED
    calls = 0

    def http_recheck_already(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/api/v1/guest/config":
            return httpx.Response(200, json={"code": 200, "data": {"enable_checkin": "true"}})
        if request.url.path == "/api/v1/tg/info":
            calls += 1
            return httpx.Response(
                200,
                json={"code": 200, "data": {"has_check_in": calls >= 2, "balance": 407}},
            )
        return httpx.Response(500, json={"code": 500, "message": "Failed to check in", "data": None})

    http_a = RetryAsyncClient(timeout=5, max_retries=0)
    http_a._client = httpx.AsyncClient(transport=httpx.MockTransport(http_recheck_already))
    res_already = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_a, timeout=2
    ).run()
    await http_a.aclose()
    assert res_already.status == CheckinStatus.ALREADY_SIGNED
    assert res_already.total_points == 407

    # 4. 签到返回 200 但缺 coin / 负 coin / 非预期 code+Success -> 均返回 UNKNOWN 绝不假成功
    def http_unknown(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/guest/config":
            return httpx.Response(200, json={"code": 200, "data": {"enable_checkin": "true"}})
        if request.url.path == "/api/v1/tg/info":
            return httpx.Response(200, json={"code": 200, "data": {"has_check_in": False, "balance": 50}})
        return httpx.Response(200, json={"code": 200, "message": "Success", "data": {}})

    http_u = RetryAsyncClient(timeout=5, max_retries=0)
    http_u._client = httpx.AsyncClient(transport=httpx.MockTransport(http_unknown))
    res_unknown = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_u, timeout=2
    ).run()
    await http_u.aclose()
    assert res_unknown.status == CheckinStatus.UNKNOWN
    assert not res_unknown.is_success

    # 4b. /tg/info 返回非预期 code 且带通用 Success 文案与敏感字段 -> 必须返回 UNKNOWN 且彻底脱敏
    def http_info_weird_code(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 0,
                "message": "Success",
                "data": {
                    "telegram_id": 123456789,
                    "emby_id": "secret_emby_id",
                    "password": "SuperSecretPassword",
                },
            },
        )

    http_redact = RetryAsyncClient(timeout=5, max_retries=0)
    http_redact._client = httpx.AsyncClient(transport=httpx.MockTransport(http_info_weird_code))
    res_redact = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_redact, timeout=2
    ).run()
    await http_redact.aclose()
    assert res_redact.status == CheckinStatus.UNKNOWN
    assert "SuperSecretPassword" not in res_redact.message
    assert "secret_emby_id" not in res_redact.message
    assert "123456789" not in res_redact.message

    # 4c. 仅配置 options.api_base（含误拼 /api/v1）时自动去重并同步 web_app_url，且 guest/config 503 不重试
    guest_calls = 0

    def http_custom_base(request: httpx.Request) -> httpx.Response:
        nonlocal guest_calls
        assert str(request.url).startswith("https://mirror.nebula-media.org/api/v1/")
        assert request.headers["Origin"] == "https://mirror.nebula-media.org"
        if request.url.path == "/api/v1/guest/config":
            guest_calls += 1
            return httpx.Response(503)
        if request.url.path == "/api/v1/tg/info":
            return httpx.Response(200, json={"code": 200, "data": {"has_check_in": False, "balance": 10}})
        if request.url.path == "/api/v1/tg/checkin":
            return httpx.Response(200, json={"code": 200, "message": "Success", "data": {"coin": -1}})
        return httpx.Response(404)

    http_cb = RetryAsyncClient(timeout=5, max_retries=2, backoff_base=0.01)
    http_cb._client = httpx.AsyncClient(transport=httpx.MockTransport(http_custom_base))
    cfg_custom = TelegramServiceConfig(
        name="Nebula",
        handler="nebula",
        bot_username="Nebula_Account_bot",
        options={"api_base": "https://mirror.nebula-media.org/api/v1/"},
    )
    handler_cb = NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg_custom, "主账号", http_client=http_cb, timeout=2
    )
    assert handler_cb.api_base == "https://mirror.nebula-media.org"
    assert handler_cb.web_app_url == "https://mirror.nebula-media.org"
    res_neg_coin = await handler_cb.run()
    await http_cb.aclose()
    assert guest_calls == 1
    assert res_neg_coin.status == CheckinStatus.UNKNOWN

    # 4d. 仅配置带子路径的 options.web_app_url 时，api_base 自动提取纯 origin，不拼出子路径 404
    cfg_subpath = TelegramServiceConfig(
        name="Nebula",
        handler="nebula",
        bot_username="Nebula_Account_bot",
        options={"web_app_url": "https://mirror.nebula-media.org/dashboard/"},
    )
    handler_sub = NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg_subpath, "主账号", timeout=2
    )
    assert handler_sub.web_app_url == "https://mirror.nebula-media.org/dashboard"
    assert handler_sub.api_base == "https://mirror.nebula-media.org"

    # 5. HTTP 400 sign is missing、HTTP 429 频率限制、请求超时 TIMEOUT、initData 缺失 ERROR
    http_400 = RetryAsyncClient(timeout=5, max_retries=0)
    http_400._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(400, json={"code": 400, "message": "sign is missing", "data": None})
        )
    )
    res_400 = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_400, timeout=2
    ).run()
    await http_400.aclose()
    assert res_400.status == CheckinStatus.FAILED
    assert "sign is missing" in (res_400.error or "")

    http_429 = RetryAsyncClient(timeout=5, max_retries=0)
    http_429._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(429, text="Too Many Requests"))
    )
    res_429 = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_429, timeout=2
    ).run()
    await http_429.aclose()
    assert res_429.status == CheckinStatus.FAILED
    assert "429" in (res_429.error or "")

    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    http_to = RetryAsyncClient(timeout=5, max_retries=0)
    http_to._client = httpx.AsyncClient(transport=httpx.MockTransport(raise_timeout))
    res_to = await NebulaHandler(
        tg.open_bot_session("Nebula_Account_bot", 2), cfg, "主账号", http_client=http_to, timeout=2
    ).run()
    await http_to.aclose()
    assert res_to.status == CheckinStatus.TIMEOUT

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


# ==================== ZZM (这只猫 Emby 双通道签到：面板算术验证 + Mini App Cookie API) ====================

ZZM_PANEL_TEXT = (
    "✨ 只有你想见我的时候我们的相遇才有意义\n\n"
    "🍉你好鸭 *** 请选择功能👇\n\n"
    "🌐 使用 MINIAPP 可以求片、工单、商店等。点击下方 MINIAPP 按钮进入。"
)

ZZM_MYINFO_NORMAL = (
    "· 🍉 TG&名称 | ***\n"
    "· 🍒 识别のID | ***\n"
    "· 🍓 当前状态 | 正常 / LV1\n"
    "· 🍥 持有猫币 | 5199\n"
    "· 💠 账号名称 | ***\n"
    "· 🚨 到期时间 | 2027-01-12 01:30:09\n"
    "· 🔋 上次活动 | 2026-12-01 09:08:41\n"
    "· 📅 过去30天 | 0 分钟"
)


def _zzm_panel_buttons(mini_url: str = "https://user.covh.eu.org/mini") -> list[list[FakeButton]]:
    return [
        [FakeButton("🌐 MINIAPP", callback_data=None, web_app=FakeWebApp(mini_url))],
        [FakeButton("️👥 用户功能", b"members"), FakeButton("🌐 服务器", b"server")],
        [FakeButton("🎯 签到", b"checkin")],
    ]


def test_zzm_solve_math_expression_handles_operators_and_rejects_unsafe() -> None:
    assert solve_math_expression("🧮 签到验证\n\n4 + 5 = ?\n\n请选择正确答案") == 9
    assert solve_math_expression("🧮 签到验证\n\n6 \u2212 5 = ?\n\n请选择正确答案，答对后完成签到。") == 1
    assert solve_math_expression("12 - 7 = ？") == 5
    assert solve_math_expression("12 – 7 = ?") == 5
    assert solve_math_expression("\u22123 + 8 = ?") == 5
    assert solve_math_expression("6 × 7 = ?") == 42
    assert solve_math_expression("6 ⋅ 7 = ?") == 42
    assert solve_math_expression("18 ÷ 3 = ?") == 6
    assert solve_math_expression("3 ＋ 4 － 2 ＝ ?") == 5
    assert solve_math_expression("(4 + 5) × 2 = ?") == 18
    assert solve_math_expression("( 4 + 5 ) × 2 = ？") == 18
    assert solve_math_expression("4 + 5 = 9") is None  # 已有答案的普通等式不误判为待解题目
    assert solve_math_expression("当前等级 1\n- 2026 = 正常") is None  # 禁止跨行误拼数字
    assert solve_math_expression("7 ÷ 2 = ?") is None  # 非整除拒绝猜测
    assert solve_math_expression("__import__('os') = ?") is None
    assert solve_math_expression("无算术题文案") is None


async def test_zzm_dual_checkin_both_success_sums_points_and_keeps_cookie_isolated() -> None:
    """完整复现 2026-12-14 现场双签成功时序：面板算术题 +6 -> 网页 API +6 -> 合计 +12、余额 5199"""
    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            # 模拟并发系统推送【到期检测】先于主面板到达
            client.push_bot_message(
                text="【到期检测】\n#id*** 续期账户 ***\n在当前时间自动续期30天\n📅实时到期: 2027-01-12 01:30:09"
            )
            client.push_bot_message(
                text=ZZM_PANEL_TEXT,
                buttons=_zzm_panel_buttons("https://user.covh.eu.org/mini"),
            )

    def on_click(client: FakeTelegramClient, msg_id: int, data: bytes) -> str | None:
        if data == b"checkin":
            # 注意故意把 "19" 放前面，验证不会错匹配，必须精准命中 "9"
            client.push_bot_message(
                text=(
                    "🧮 签到验证\n\n"
                    "4 + 5 = ?\n\n"
                    "请选择正确答案，答对后完成签到。\n"
                    "题目 2 分钟有效，每题只能选择一次。"
                ),
                buttons=[
                    [FakeButton("19", b"checkin:tok1:0"), FakeButton("7", b"checkin:tok1:1")],
                    [FakeButton("10", b"checkin:tok1:2"), FakeButton("9", b"checkin:tok1:3")],
                ],
            )
            return None
        if data == b"checkin:tok1:3":
            # 真实线上时序：先弹过渡提示“答案正确，正在签到…”，再原地编辑原题消息为签到成功
            client.edit_bot_message(
                msg_id,
                text="🎉 签到成功 | 6 猫币\n💴 当前持有 | 5193 猫币\n⏳ 签到日期 | 2026-12-14",
                buttons=[],
            )
            return "答案正确，正在签到…"
        return "答案错误"

    seen_cookies: list[str] = []

    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/telegram":
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["initData"] == "query_id=zzm_ok"
            return httpx.Response(
                200,
                headers={"Set-Cookie": "qp_session=sess_abc123; Path=/; HttpOnly"},
                json={"ok": True, "data": {"user": {"status": "normal"}}, "message": "OK"},
            )
        if request.url.path == "/api/user/profile":
            seen_cookies.append(request.headers.get("cookie", ""))
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "data": {
                        "profile": {
                            "score": 5193,
                            "checkedInToday": False,
                            "expiry": "2027-01-12 01:30:09",
                            "status": "normal",
                            "statusText": "正常用户",
                            "expired": False,
                            "isWhitelist": False,
                        }
                    },
                    "message": "OK",
                },
            )
        if request.url.path == "/api/user/checkin":
            seen_cookies.append(request.headers.get("cookie", ""))
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "data": {
                        "awardedNow": True,
                        "reward": 6,
                        "newScore": 5199,
                        "businessDay": "2026-12-14",
                    },
                    "message": "签到成功，+6 积分",
                },
            )
        return httpx.Response(404)

    tg = FakeTelegramClient(
        on_send=on_send,
        on_click=on_click,
        web_app_init_data="query_id=zzm_ok",
    )
    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    cfg = TelegramServiceConfig(name="这只猫 Emby", handler="zzm", bot_username="zzmeb_bot")

    result = await ZzmHandler(
        tg.open_bot_session("zzmeb_bot", 2),
        cfg,
        "bbbzddd",
        http_client=http,
        timeout=2,
    ).run()
    await http.aclose()

    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 12
    assert result.total_points == 5199
    assert result.points_unit == "猫币"
    assert result.extra_info == {"双签": "面板+6 / 网页+6", "到期": "2027-01-12 01:30"}
    assert seen_cookies == ["qp_session=sess_abc123", "qp_session=sess_abc123"]
    assert tg.web_app_requests == [("https://user.covh.eu.org/mini", False)]
    # Mini App 档案已完整提供余额与到期，不应再发多余的 /myinfo
    assert "/myinfo" not in tg.sent_texts
    assert tg.marked_read_chats == ["zzmeb_bot"]


async def test_zzm_dual_already_signed_and_awarded_now_false_no_double_count() -> None:
    """双通道均已签到 & Mini App POST 返回 awardedNow=false 时不重复计分"""
    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            client.push_bot_message(text=ZZM_PANEL_TEXT, buttons=_zzm_panel_buttons())

    # 1. 面板弹窗已签 + profile.checkedInToday=True
    def http_already(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/telegram":
            return httpx.Response(
                200,
                headers={"Set-Cookie": "qp_session=s1; Path=/"},
                json={"ok": True, "data": {}, "message": "OK"},
            )
        if request.url.path == "/api/user/profile":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "data": {
                        "profile": {
                            "score": 5199,
                            "checkedInToday": True,
                            "expiry": "2027-01-12 01:30:09",
                            "status": "normal",
                            "expired": False,
                            "isWhitelist": True,
                        }
                    },
                    "message": "OK",
                },
            )
        return httpx.Response(500)

    tg1 = FakeTelegramClient(
        on_send=on_send,
        on_click=lambda _c, _m, _d: "⭕ 您今天已经签到过了！",
        web_app_init_data="init=1",
    )
    http1 = RetryAsyncClient(timeout=5, max_retries=0)
    http1._client = httpx.AsyncClient(transport=httpx.MockTransport(http_already))
    cfg = TelegramServiceConfig(name="这只猫 Emby", handler="zzm", bot_username="zzmeb_bot")

    res1 = await ZzmHandler(
        tg1.open_bot_session("zzmeb_bot", 2), cfg, "bbbzddd", http_client=http1, timeout=2
    ).run()
    await http1.aclose()

    assert res1.status == CheckinStatus.ALREADY_SIGNED
    assert res1.points_earned is None
    assert res1.total_points == 5199
    assert res1.extra_info == {"双签": "面板已签 / 网页已签", "到期": "白名单(永久)"}

    # 2. 面板已签 + profile 未签但 POST /api/user/checkin 返回 awardedNow=false（历史已签）
    def http_race_already(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/telegram":
            return httpx.Response(
                200,
                headers={"Set-Cookie": "qp_session=s2; Path=/"},
                json={"ok": True, "data": {}, "message": "OK"},
            )
        if request.url.path == "/api/user/profile":
            return httpx.Response(
                200,
                json={"ok": True, "data": {"profile": {"score": 5199, "checkedInToday": False}}},
            )
        if request.url.path == "/api/user/checkin":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "data": {"awardedNow": False, "reward": 6, "newScore": 5199},
                    "message": "今天已经签到过了，当前余额已同步",
                },
            )
        return httpx.Response(404)

    tg2 = FakeTelegramClient(
        on_send=on_send,
        on_click=lambda _c, _m, _d: "⭕ 您今天已经签到过了！",
        web_app_init_data="init=2",
    )
    http2 = RetryAsyncClient(timeout=5, max_retries=0)
    http2._client = httpx.AsyncClient(transport=httpx.MockTransport(http_race_already))
    res2 = await ZzmHandler(
        tg2.open_bot_session("zzmeb_bot", 2), cfg, "bbbzddd", http_client=http2, timeout=2
    ).run()
    await http2.aclose()

    assert res2.status == CheckinStatus.ALREADY_SIGNED
    assert res2.points_earned is None
    assert res2.total_points == 5199
    assert res2.extra_info["双签"] == "面板已签 / 网页已签"


async def test_zzm_partial_failure_does_not_fake_success_and_unknown_not_success() -> None:
    """单边成功 + 另一边失败必须暴露失败状态，未知响应绝不假成功"""
    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            client.push_bot_message(text=ZZM_PANEL_TEXT, buttons=_zzm_panel_buttons())

    def on_click_bot_ok(client: FakeTelegramClient, msg_id: int, data: bytes) -> str | None:
        if data == b"checkin":
            client.push_bot_message(
                text="🧮 签到验证\n\n2 + 3 = ?",
                buttons=[[FakeButton("5", b"checkin:t:0"), FakeButton("8", b"checkin:t:1")]],
            )
            return None
        client.edit_bot_message(
            msg_id,
            text="🎉 签到成功 | 6 猫币\n💴 当前持有 | 5193 猫币\n⏳ 签到日期 | 2026-12-14",
            buttons=[],
        )
        return "答案正确，正在签到…"

    # 1. 面板成功 + Mini App 授权 400 失败 -> 总体 FAILED，双签保留“面板+6 / 网页失败”
    http_fail = RetryAsyncClient(timeout=5, max_retries=0)
    http_fail._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                400,
                json={"ok": False, "message": "Telegram 授权数据无效", "code": "invalid_input"},
            )
        )
    )
    tg = FakeTelegramClient(
        on_send=on_send,
        on_click=on_click_bot_ok,
        web_app_init_data="bad_init",
    )
    cfg = TelegramServiceConfig(name="这只猫 Emby", handler="zzm", bot_username="zzmeb_bot")

    res = await ZzmHandler(
        tg.open_bot_session("zzmeb_bot", 2), cfg, "bbbzddd", http_client=http_fail, timeout=2
    ).run()
    await http_fail.aclose()

    assert res.status == CheckinStatus.FAILED
    assert res.extra_info["双签"] == "面板+6 / 网页失败"
    assert "Telegram 授权数据无效" in (res.error or "")

    # 2. Mini App 返回缺少 awardedNow 的未知结构 -> 返回 UNKNOWN，拒绝假成功
    def http_unknown(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/telegram":
            return httpx.Response(
                200,
                headers={"Set-Cookie": "qp_session=u1; Path=/"},
                json={"ok": True, "data": {}},
            )
        if request.url.path == "/api/user/profile":
            return httpx.Response(
                200,
                json={"ok": True, "data": {"profile": {"score": 100, "checkedInToday": False}}},
            )
        return httpx.Response(200, json={"ok": True, "data": {"unexpected": 1}})

    http_u = RetryAsyncClient(timeout=5, max_retries=0)
    http_u._client = httpx.AsyncClient(transport=httpx.MockTransport(http_unknown))
    tg_u = FakeTelegramClient(web_app_init_data="init_u")
    cfg_mini = TelegramServiceConfig(
        name="这只猫 Emby",
        handler="zzm",
        bot_username="zzmeb_bot",
        options={"mode": "miniapp"},
    )
    res_u = await ZzmHandler(
        tg_u.open_bot_session("zzmeb_bot", 2), cfg_mini, "bbbzddd", http_client=http_u, timeout=2
    ).run()
    await http_u.aclose()

    assert res_u.status == CheckinStatus.UNKNOWN


async def test_zzm_bot_only_mode_enriches_via_myinfo_and_degrades_gracefully() -> None:
    """mode=bot 重复签到弹窗无余额 -> 自动通过 /myinfo 补全余额、到期与异常状态；补查超时静默降级"""
    abnormal_myinfo = ZZM_MYINFO_NORMAL.replace("正常 / LV1", "已冻结 / LV1")

    def on_send_ok(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            client.push_bot_message(text=ZZM_PANEL_TEXT, buttons=_zzm_panel_buttons())
        elif text == "/myinfo":
            client.push_bot_message(text=abnormal_myinfo)

    tg_ok = FakeTelegramClient(
        on_send=on_send_ok,
        on_click=lambda _c, _m, _d: "⭕ 您今天已经签到过了！",
    )
    cfg_bot = TelegramServiceConfig(
        name="这只猫 Emby",
        handler="zzm",
        bot_username="zzmeb_bot",
        options={"mode": "bot"},
    )
    res_ok = await ZzmHandler(
        tg_ok.open_bot_session("zzmeb_bot", 2), cfg_bot, "bbbzddd", timeout=2
    ).run()
    assert res_ok.status == CheckinStatus.ALREADY_SIGNED
    assert res_ok.total_points == 5199
    assert res_ok.extra_info == {"到期": "2027-01-12 01:30", "状态": "已冻结 / LV1"}

    # 补查 /myinfo 无回复超时时静默降级，不覆盖主签到结果
    def on_send_timeout(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/start":
            client.push_bot_message(text=ZZM_PANEL_TEXT, buttons=_zzm_panel_buttons())
        # /myinfo 故意不回复

    tg_to = FakeTelegramClient(
        on_send=on_send_timeout,
        on_click=lambda _c, _m, _d: "⭕ 您今天已经签到过了！",
    )
    res_to = await ZzmHandler(
        tg_to.open_bot_session("zzmeb_bot", 1), cfg_bot, "bbbzddd", timeout=1
    ).run()
    assert res_to.status == CheckinStatus.ALREADY_SIGNED
    assert res_to.total_points is None
    assert tg_to.marked_read_chats == ["zzmeb_bot"]


async def test_zzm_shared_http_client_isolates_cookies_across_accounts() -> None:
    """回归测试：多账号共享同一个 RetryAsyncClient 时，后一个账号登录绝不携带前一个账号的 qp_session"""
    login_cookies_seen: list[str | None] = []
    profile_cookies_seen: list[str | None] = []

    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/telegram":
            login_cookies_seen.append(request.headers.get("cookie"))
            payload = json.loads(request.content.decode("utf-8"))
            sess = "ACC1" if payload["initData"] == "init_acc1" else "ACC2"
            return httpx.Response(
                200,
                headers={"Set-Cookie": f"qp_session={sess}; Path=/; HttpOnly"},
                json={"ok": True, "data": {}, "message": "OK"},
            )
        if request.url.path == "/api/user/profile":
            profile_cookies_seen.append(request.headers.get("cookie"))
            return httpx.Response(
                200,
                json={"ok": True, "data": {"profile": {"score": 100, "checkedInToday": True}}},
            )
        return httpx.Response(404)

    shared_http = RetryAsyncClient(timeout=5, max_retries=0)
    shared_http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_handler))
    cfg = TelegramServiceConfig(
        name="这只猫 Emby",
        handler="zzm",
        bot_username="zzmeb_bot",
        options={"mode": "miniapp"},
    )

    tg1 = FakeTelegramClient(web_app_init_data="init_acc1")
    tg2 = FakeTelegramClient(web_app_init_data="init_acc2")

    res1 = await ZzmHandler(
        tg1.open_bot_session("zzmeb_bot", 2), cfg, "账号1", http_client=shared_http, timeout=2
    ).run()
    res2 = await ZzmHandler(
        tg2.open_bot_session("zzmeb_bot", 2), cfg, "账号2", http_client=shared_http, timeout=2
    ).run()

    remaining_cookies = dict(shared_http._client.cookies)
    await shared_http.aclose()

    assert res1.status == CheckinStatus.ALREADY_SIGNED
    assert res2.status == CheckinStatus.ALREADY_SIGNED
    # 两次登录都绝不能带上残留 Cookie
    assert login_cookies_seen == [None, None]
    assert profile_cookies_seen == ["qp_session=ACC1", "qp_session=ACC2"]
    assert remaining_cookies == {}
    # 纯 miniapp 模式下绝不向 Bot 发 /myinfo，也不强行标已读
    assert "/myinfo" not in tg1.sent_texts
    assert tg1.marked_read_chats == []
    assert tg2.marked_read_chats == []

    # 3. GET /api/user/profile 返回 HTTP 200 + ok=false 带业务 message -> 精确判 FAILED 并保留文案
    def http_profile_biz_fail(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/telegram":
            return httpx.Response(
                200,
                headers={"Set-Cookie": "qp_session=pfail; Path=/"},
                json={"ok": True, "data": {}},
            )
        return httpx.Response(200, json={"ok": False, "message": "账号未开通或已封禁"})

    http_pf = RetryAsyncClient(timeout=5, max_retries=0)
    http_pf._client = httpx.AsyncClient(transport=httpx.MockTransport(http_profile_biz_fail))
    tg_pf = FakeTelegramClient(web_app_init_data="init_pf")
    res_pf = await ZzmHandler(
        tg_pf.open_bot_session("zzmeb_bot", 2), cfg, "账号3", http_client=http_pf, timeout=2
    ).run()
    await http_pf.aclose()
    assert res_pf.status == CheckinStatus.FAILED
    assert res_pf.error == "账号未开通或已封禁"


async def test_zzm_failed_priority_unrecognized_challenge_and_channel_exception_isolation() -> None:
    """回归测试：失败优先于余额文案、未识别新题型返回 UNKNOWN、单通道异常不阻断另一通道"""
    cfg_bot = TelegramServiceConfig(
        name="这只猫 Emby",
        handler="zzm",
        bot_username="zzmeb_bot",
        options={"mode": "bot"},
    )

    # 1. 失败文案同时出现“当前持有 500 猫币” -> 必须判 FAILED，绝不假成功
    tg_fail = FakeTelegramClient(
        on_send=lambda c, t, _sid: c.push_bot_message(text=ZZM_PANEL_TEXT, buttons=_zzm_panel_buttons()) if t == "/start" else None,
        on_click=lambda _c, _m, _d: "❌ 签到失败，您当前持有 500 猫币但账号无权签到",
    )
    res_fail = await ZzmHandler(tg_fail.open_bot_session("zzmeb_bot", 2), cfg_bot, "a", timeout=2).run()
    assert res_fail.status == CheckinStatus.FAILED

    # 2. 无法解析的新题型（含“每题只能选择一次”说明文字）-> 必须判 UNKNOWN 而非误判 FAILED
    def on_click_weird_challenge(client: FakeTelegramClient, _mid: int, _data: bytes) -> None:
        client.push_bot_message(
            text="🧮 签到验证\n\n三加五等于几？\n\n题目 2 分钟有效，每题只能选择一次。",
            buttons=[[FakeButton("8", b"checkin:w:0"), FakeButton("9", b"checkin:w:1")]],
        )
        return None

    tg_weird = FakeTelegramClient(
        on_send=lambda c, t, _sid: c.push_bot_message(text=ZZM_PANEL_TEXT, buttons=_zzm_panel_buttons()) if t == "/start" else None,
        on_click=on_click_weird_challenge,
    )
    res_weird = await ZzmHandler(tg_weird.open_bot_session("zzmeb_bot", 2), cfg_bot, "a", timeout=2).run()
    assert res_weird.status == CheckinStatus.UNKNOWN

    # 3. 通道 A 抛意外异常 -> 仍应执行通道 B（Mini App），保留网页 +6 并暴露面板异常
    def on_send_boom(_client: FakeTelegramClient, _text: str, _sid: int) -> None:
        raise RuntimeError("模拟 Pyrogram RPC 故障")

    def http_mini_ok(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/telegram":
            return httpx.Response(
                200,
                headers={"Set-Cookie": "qp_session=iso1; Path=/"},
                json={"ok": True, "data": {}},
            )
        if request.url.path == "/api/user/profile":
            return httpx.Response(
                200,
                json={"ok": True, "data": {"profile": {"score": 500, "checkedInToday": False}}},
            )
        if request.url.path == "/api/user/checkin":
            return httpx.Response(
                200,
                json={"ok": True, "data": {"awardedNow": True, "reward": 6, "newScore": 506}},
            )
        return httpx.Response(404)

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(http_mini_ok))
    tg_boom = FakeTelegramClient(on_send=on_send_boom, web_app_init_data="init_iso")
    cfg_both = TelegramServiceConfig(name="这只猫 Emby", handler="zzm", bot_username="zzmeb_bot")

    res_iso = await ZzmHandler(
        tg_boom.open_bot_session("zzmeb_bot", 2), cfg_both, "a", http_client=http, timeout=2
    ).run()
    await http.aclose()

    assert res_iso.status == CheckinStatus.ERROR
    assert res_iso.total_points == 506
    assert res_iso.extra_info["双签"] == "面板异常 / 网页+6"
    assert "面板签到异常" in (res_iso.error or "")

    # 4. 负数干扰按钮不误匹配正数答案
    from autosignin.services.telegram.zzm import _find_answer_button

    neg_msg = FakeMessage(
        id=99,
        text="2 + 3 = ?",
        reply_markup=None,
    )
    from .conftest import FakeMarkup

    neg_msg.reply_markup = FakeMarkup(
        [[FakeButton("A. -5", b"a"), FakeButton("B. 15", b"b")]]
    )
    assert _find_answer_button(neg_msg, 5) is None
    neg_msg.reply_markup = FakeMarkup(
        [[FakeButton("A. \u22125", b"a"), FakeButton("B. 15", b"b")]]
    )
    assert _find_answer_button(neg_msg, 5) is None
    neg_btn = _find_answer_button(neg_msg, -5)
    assert neg_btn is not None and neg_btn.text == "A. \u22125"
    neg_msg.reply_markup = FakeMarkup(
        [[FakeButton("A. -5", b"a"), FakeButton("B. 5", b"b")]]
    )
    matched_btn = _find_answer_button(neg_msg, 5)
    assert matched_btn is not None and matched_btn.text == "B. 5"
