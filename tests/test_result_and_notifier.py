"""结果统计、HTML 安全转义、4096 自动分片与 Telegram Bot 推送单元测试。"""
import json

import httpx

from autosignin.core.config import NotificationChannelConfig
from autosignin.core.http_client import RetryAsyncClient
from autosignin.core.result import CheckinReport, CheckinResult, CheckinStatus
from autosignin.notifiers.telegram import (
    TelegramBotNotifier,
    render_telegram_html,
    split_message_chunks,
)


def test_report_counts_include_no_handler_and_unknown() -> None:
    report = CheckinReport()
    report.add_result(CheckinResult(CheckinStatus.SUCCESS, "A", "acc1"))
    report.add_result(CheckinResult(CheckinStatus.ALREADY_SIGNED, "B", "acc1"))
    report.add_result(CheckinResult(CheckinStatus.FAILED, "C", "acc1"))
    report.add_result(CheckinResult(CheckinStatus.NO_HANDLER, "D", "acc1"))
    report.add_result(CheckinResult(CheckinStatus.UNKNOWN, "E", "acc1"))
    report.finalize()

    assert report.total_count == 5
    assert report.success_count == 1
    assert report.already_count == 1
    assert report.failed_count == 3


def test_telegram_html_unified_format_hides_raw_message_and_escapes() -> None:
    report = CheckinReport()
    report.add_result(
        CheckinResult(
            status=CheckinStatus.SUCCESS,
            service_name="Svc_<test>&1",
            account_name="user_name_with_underscore",
            message="很长很杂乱的机器人原始回复 <script>alert(1)</script>",
            points_earned=10,
            total_points=200,
            points_unit="金币",
            extra_info={"连续签到": "7天 & <VIP>"},
        )
    )
    report.add_result(
        CheckinResult(
            status=CheckinStatus.FAILED,
            service_name="终点站",
            account_name="user_name_with_underscore",
            message="机器人原始失败全文不应推送",
            error="验证失败 <tag>",
        )
    )
    report.add_result(
        CheckinResult(
            status=CheckinStatus.SUCCESS,
            service_name="外部站点",
            account_name="独立任务",
            channel="http",
            message="HTTP raw response",
        )
    )
    report.finalize()

    html_output = render_telegram_html(report)
    # 1. 不包含机器人原始 message
    assert "很长很杂乱的机器人原始回复" not in html_output
    assert "机器人原始失败全文不应推送" not in html_output
    assert "HTTP raw response" not in html_output
    # 2. 按账号/通道分组并正确转义特殊字符
    assert "👤 <b>user_name_with_underscore</b>" in html_output
    assert "🌐 <b>独立任务</b>" in html_output
    assert "Svc_&lt;test&gt;&amp;1" in html_output
    assert "<code>+10</code> 金币 ｜ 当前 <code>200</code> 金币 ｜ 连续签到: <code>7天 &amp; &lt;VIP&gt;</code>" in html_output
    assert "原因: <code>验证失败 &lt;tag&gt;</code>" in html_output
    assert "<script>" not in html_output

    # 3. 控制台纯文本报告仍保留原始响应便于排查
    plain_output = report.to_plain_text()
    assert "很长很杂乱的机器人原始回复" in plain_output
    assert "机器人原始失败全文不应推送" in plain_output


def test_split_message_chunks_respects_limit() -> None:
    lines = [f"第 {i:03d} 行签到摘要内容 " + ("A" * 80) for i in range(60)]
    long_text = "\n".join(lines)
    assert len(long_text) > 4096

    chunks = split_message_chunks(long_text, max_length=1000)
    assert len(chunks) > 1
    assert all(len(c) <= 1000 for c in chunks)
    assert "\n".join(chunks) == long_text

    # 超长单行兜底切分
    huge_line = "X" * 2500
    line_chunks = split_message_chunks(huge_line, max_length=1000)
    assert [len(c) for c in line_chunks] == [1000, 1000, 500]


async def test_telegram_bot_notifier_sends_html_and_chunks() -> None:
    sent_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_requests.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent_requests)}})

    http = RetryAsyncClient(timeout=5, max_retries=1, backoff_base=0.01)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    report = CheckinReport()
    for i in range(60):
        report.add_result(
            CheckinResult(
                status=CheckinStatus.SUCCESS,
                service_name=f"Service_{i:02d}_LongName",
                account_name=f"账号_{i // 10}",
                points_earned=5,
                total_points=100 + i,
                extra_info={"备注": "正常签到完成" * 4},
            )
        )
    report.finalize()

    channel_cfg = NotificationChannelConfig(type="telegram", bot_token="111:TOKEN", target="12345")
    notifier = TelegramBotNotifier(channel_cfg, http_client=http)

    ok = await notifier.send(report)
    await http.aclose()

    assert ok is True
    assert len(sent_requests) >= 2
    assert all(req["parse_mode"] == "HTML" for req in sent_requests)
    assert all(len(req["text"]) <= 4096 for req in sent_requests)
