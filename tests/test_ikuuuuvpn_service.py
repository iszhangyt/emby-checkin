"""iKuuuuVPN 签到服务单元测试。"""
from autosignin.core.config import TelegramServiceConfig
from autosignin.core.registry import discover_plugins, get_service_handler
from autosignin.core.result import CheckinReport, CheckinStatus
from autosignin.notifiers.telegram import render_telegram_html
from autosignin.services.telegram.iKuuuuVPN import IkuuuuVpnHandler, parse_earned_mb
from tests.conftest import FakeMessage, FakeTelegramClient

IKUUUU_TRAFFIC_REAL_SAMPLE = (
    "您当前的流量状况：\n"
    "    今日已使用 8.3MB 0.00%\n"
    "    今日之前已使用 323.93MB 0.09%\n"
    "    未使用 345.13GB 99.91%"
)


def test_ikuuuuvpn_handler_auto_discovery_and_unit_conversion() -> None:
    discover_plugins(force=True)
    handler_cls = get_service_handler("iKuuuuVPN", expected_channel="telegram")
    assert handler_cls is IkuuuuVpnHandler

    assert parse_earned_mb("签到成功！获得了 953 MB 流量！") == 953
    assert parse_earned_mb("签到成功！获得了 500 MB！") == 500
    assert parse_earned_mb("签到成功！获得了 1.5 GB 流量！") == 1536
    assert parse_earned_mb("签到成功！获得了 512 KB 流量！") == 0.5
    assert parse_earned_mb("签到成功！获得了 1 KB 流量！") == 0.001
    assert parse_earned_mb("签到成功！获得了 500 Bytes") is None
    assert parse_earned_mb("无数字文案") is None


async def test_ikuuuuvpn_checkin_success_with_traffic_enrich_and_html_render() -> None:
    # 放入昨日旧签到历史，验证水位线机制绝不误读旧消息
    old_history = [FakeMessage(id=10, text="签到成功！获得了 2413 MB 流量！")]

    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/checkin":
            client.push_bot_message(text="签到成功！获得了 953 MB 流量！")
        elif text == "/traffic":
            client.push_bot_message(text=IKUUUU_TRAFFIC_REAL_SAMPLE)

    tg = FakeTelegramClient(initial_history=old_history, on_send=on_send)
    cfg = TelegramServiceConfig(
        name="iKuuuuVPN",
        handler="iKuuuuVPN",
        bot_username="iKuuuu_VPN_bot",
    )
    handler = IkuuuuVpnHandler(
        tg.open_bot_session("iKuuuu_VPN_bot", default_timeout=2),
        cfg,
        "moko",
        timeout=2,
    )

    result = await handler.run()
    assert result.status == CheckinStatus.SUCCESS
    assert result.points_earned == 953
    assert result.total_points is None
    assert result.points_unit == "MB"
    assert result.extra_info == {"剩余流量": "345.13GB (99.91%)", "今日已用": "8.3MB"}
    assert tg.sent_texts == ["/checkin", "/traffic"]
    assert tg.marked_read_chats == ["iKuuuu_VPN_bot"]

    # 校验推送卡片结构化渲染无单位错位
    report = CheckinReport()
    report.add_result(result)
    report.finalize()
    html_text = render_telegram_html(report)
    assert "<code>+953</code> MB" in html_text
    assert "剩余流量: <code>345.13GB (99.91%)</code>" in html_text
    assert "今日已用: <code>8.3MB</code>" in html_text


async def test_ikuuuuvpn_already_signed_and_enrich_toggle() -> None:
    def on_send(client: FakeTelegramClient, text: str, _sent_id: int) -> None:
        if text == "/checkin":
            client.push_bot_message(text="您今天已经签过到了！")
        elif text == "/traffic":
            # 模拟先到达一条无关系统推送，随后到达真正的流量回复
            client.push_bot_message(text="节点维护通知")
            client.push_bot_message(text=IKUUUU_TRAFFIC_REAL_SAMPLE)

    # 1. 默认开启补查：自动跳过无关推送提取剩余流量
    tg = FakeTelegramClient(on_send=on_send)
    cfg = TelegramServiceConfig(
        name="iKuuuuVPN",
        handler="iKuuuuVPN",
        bot_username="iKuuuu_VPN_bot",
    )
    res = await IkuuuuVpnHandler(
        tg.open_bot_session("iKuuuu_VPN_bot", 2),
        cfg,
        "moko",
        timeout=2,
    ).run()
    assert res.status == CheckinStatus.ALREADY_SIGNED
    assert res.extra_info == {"剩余流量": "345.13GB (99.91%)", "今日已用": "8.3MB"}
    assert tg.sent_texts == ["/checkin", "/traffic"]

    # 2. options.enrich_info="false" 可关闭 /traffic 补查
    tg_off = FakeTelegramClient(on_send=on_send)
    cfg_off = TelegramServiceConfig(
        name="iKuuuuVPN",
        handler="iKuuuuVPN",
        bot_username="iKuuuu_VPN_bot",
        options={"enrich_info": "false"},
    )
    res_off = await IkuuuuVpnHandler(
        tg_off.open_bot_session("iKuuuu_VPN_bot", 2),
        cfg_off,
        "moko",
        timeout=2,
    ).run()
    assert res_off.status == CheckinStatus.ALREADY_SIGNED
    assert res_off.extra_info == {}
    assert tg_off.sent_texts == ["/checkin"]


async def test_ikuuuuvpn_failed_unknown_and_timeout() -> None:
    cfg = TelegramServiceConfig(
        name="iKuuuuVPN",
        handler="iKuuuuVPN",
        bot_username="iKuuuu_VPN_bot",
    )

    # 1. 未绑定账号 -> FAILED 且不触发 /traffic
    tg_unbound = FakeTelegramClient(
        on_send=lambda c, _t, _sid: c.push_bot_message(text="您还未绑定本站账号，请先绑定后再试。")
    )
    res_unbound = await IkuuuuVpnHandler(
        tg_unbound.open_bot_session("iKuuuu_VPN_bot", 2),
        cfg,
        "moko",
        timeout=2,
    ).run()
    assert res_unbound.status == CheckinStatus.FAILED
    assert res_unbound.error == "未绑定账号"
    assert tg_unbound.sent_texts == ["/checkin"]

    # 1b. 封禁提示同时包含“绑定”二字 -> 必须归因为“账号已封禁”而非“未绑定账号”
    tg_banned = FakeTelegramClient(
        on_send=lambda c, _t, _sid: c.push_bot_message(text="您绑定的账号已被封禁，无法签到")
    )
    res_banned = await IkuuuuVpnHandler(
        tg_banned.open_bot_session("iKuuuu_VPN_bot", 2),
        cfg,
        "moko",
        timeout=2,
    ).run()
    assert res_banned.status == CheckinStatus.FAILED
    assert res_banned.error == "账号已封禁"

    # 2. 否定句包含“签到成功”及未知维护回复 -> 绝不假成功
    tg_neg = FakeTelegramClient(
        on_send=lambda c, _t, _sid: c.push_bot_message(text="未能签到成功，请稍后再试")
    )
    res_neg = await IkuuuuVpnHandler(
        tg_neg.open_bot_session("iKuuuu_VPN_bot", 2),
        cfg,
        "moko",
        timeout=2,
    ).run()
    assert res_neg.status == CheckinStatus.UNKNOWN
    assert not res_neg.is_success

    tg_unknown = FakeTelegramClient(
        on_send=lambda c, _t, _sid: c.push_bot_message(text="服务器临时维护，请稍后再试")
    )
    res_unknown = await IkuuuuVpnHandler(
        tg_unknown.open_bot_session("iKuuuu_VPN_bot", 2),
        cfg,
        "moko",
        timeout=2,
    ).run()
    assert res_unknown.status == CheckinStatus.UNKNOWN
    assert not res_unknown.is_success
    assert tg_unknown.sent_texts == ["/checkin"]

    # 2b. 空文本回复 -> UNKNOWN
    tg_empty = FakeTelegramClient(
        on_send=lambda c, _t, _sid: c.push_bot_message(text="")
    )
    res_empty = await IkuuuuVpnHandler(
        tg_empty.open_bot_session("iKuuuu_VPN_bot", 2),
        cfg,
        "moko",
        timeout=2,
    ).run()
    assert res_empty.status == CheckinStatus.UNKNOWN

    # 3. 无回复超时 -> TIMEOUT
    tg_timeout = FakeTelegramClient()
    res_timeout = await IkuuuuVpnHandler(
        tg_timeout.open_bot_session("iKuuuu_VPN_bot", 1),
        cfg,
        "moko",
        timeout=1,
    ).run()
    assert res_timeout.status == CheckinStatus.TIMEOUT


async def test_ikuuuuvpn_traffic_enrich_error_degrades_gracefully() -> None:
    def on_send(client: FakeTelegramClient, text: str, _sid: int) -> None:
        if text == "/checkin":
            client.push_bot_message(text="签到成功！获得了 1200 MB 流量！")
        elif text == "/traffic":
            raise RuntimeError("模拟网络抖动")

    tg = FakeTelegramClient(on_send=on_send)
    cfg = TelegramServiceConfig(
        name="iKuuuuVPN",
        handler="iKuuuuVPN",
        bot_username="iKuuuu_VPN_bot",
    )
    res = await IkuuuuVpnHandler(
        tg.open_bot_session("iKuuuu_VPN_bot", 2),
        cfg,
        "moko",
        timeout=2,
    ).run()

    assert res.status == CheckinStatus.SUCCESS
    assert res.points_earned == 1200
    assert res.extra_info == {}
    assert tg.marked_read_chats == ["iKuuuu_VPN_bot"]


async def test_ikuuuuvpn_traffic_negative_balance_and_timeout_degrade() -> None:
    cfg = TelegramServiceConfig(
        name="iKuuuuVPN",
        handler="iKuuuuVPN",
        bot_username="iKuuuu_VPN_bot",
    )

    # 1. 流量超额负值与 B 单位正常提取
    def on_send_neg(client: FakeTelegramClient, text: str, _sid: int) -> None:
        if text == "/checkin":
            client.push_bot_message(text="您今日已签过到！")
        elif text == "/traffic":
            client.push_bot_message(
                text=(
                    "您当前的流量状况：\n"
                    "    今日已使用 512B 0.00%\n"
                    "    未使用 -1.25GB 0.00%"
                )
            )

    tg_neg = FakeTelegramClient(on_send=on_send_neg)
    res_neg = await IkuuuuVpnHandler(
        tg_neg.open_bot_session("iKuuuu_VPN_bot", 2),
        cfg,
        "moko",
        timeout=2,
    ).run()
    assert res_neg.status == CheckinStatus.ALREADY_SIGNED
    assert res_neg.extra_info == {"剩余流量": "-1.25GB (0.00%)", "今日已用": "512B"}

    # 2. /traffic 无回复超时 -> 静默降级保持主签到成功
    def on_send_timeout(client: FakeTelegramClient, text: str, _sid: int) -> None:
        if text == "/checkin":
            client.push_bot_message(text="签到成功！获得了 888 MB 流量！")

    tg_to = FakeTelegramClient(on_send=on_send_timeout)
    res_to = await IkuuuuVpnHandler(
        tg_to.open_bot_session("iKuuuu_VPN_bot", 1),
        cfg,
        "moko",
        timeout=1,
    ).run()
    assert res_to.status == CheckinStatus.SUCCESS
    assert res_to.points_earned == 888
    assert res_to.extra_info == {}
