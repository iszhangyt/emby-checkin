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


def test_telegram_html_escapes_special_characters() -> None:
    report = CheckinReport()
    report.add_result(
        CheckinResult(
            status=CheckinStatus.SUCCESS,
            service_name="Svc_<test>&1",
            account_name="user_name_with_underscore",
            message="获得 *10* 积分 <script>alert(1)</script> & _ok_",
            points_earned=10,
            total_points=200,
        )
    )
    report.finalize()

    html_output = render_telegram_html(report)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_output
    assert "Svc_&lt;test&gt;&amp;1" in html_output
    assert "user_name_with_underscore" in html_output
    assert "<script>" not in html_output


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
    for i in range(40):
        report.add_result(
            CheckinResult(
                status=CheckinStatus.SUCCESS,
                service_name=f"Service_{i}",
                account_name="主账号",
                message="详情内容_" + ("测试" * 60),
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
