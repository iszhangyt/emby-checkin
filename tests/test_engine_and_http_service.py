"""调度引擎异常隔离、资源及时释放与外部 HTTP 服务扩展单元测试。"""
from autosignin.core.config import (
    AppConfig,
    ExternalServiceConfig,
    NotificationChannelConfig,
    NotificationsConfig,
    SettingsConfig,
    TelegramAccountConfig,
    TelegramConfig,
    TelegramServiceConfig,
)
from autosignin.core.engine import CheckinEngine
from autosignin.core.registry import register_notifier, register_service
from autosignin.core.result import CheckinReport, CheckinResult, CheckinStatus
from autosignin.flows.base import BaseHttpHandler, BaseTelegramHandler
from autosignin.notifiers.base import BaseNotifier

from .conftest import FakeTelegramClient


@register_service("_test_http_ok", channel="http")
class _DemoHttpService(BaseHttpHandler):
    points_unit = "积分"

    async def checkin(self) -> CheckinResult:
        return self.success(message="HTTP 站点签到成功", points_earned=15, total_points=150)


@register_service("_test_tg_boom", channel="telegram")
class _CrashTelegramService(BaseTelegramHandler):
    async def checkin(self) -> CheckinResult:
        raise RuntimeError("模拟单个服务崩溃")


@register_service("_test_tg_ok", channel="telegram")
class _OkTelegramService(BaseTelegramHandler):
    async def checkin(self) -> CheckinResult:
        return self.success(message="TG 服务正常", points_earned=5)


_captured_reports: list[CheckinReport] = []


@register_notifier("_test_capture")
class _CaptureNotifier(BaseNotifier):
    async def send(self, report: CheckinReport) -> bool:
        _captured_reports.append(report)
        return True


async def test_engine_isolates_account_and_service_failures_and_runs_http_service() -> None:
    _captured_reports.clear()
    created_clients: list[FakeTelegramClient] = []

    def tg_factory(session_name: str, **_kwargs) -> FakeTelegramClient:
        if session_name == "broken_session":
            client = FakeTelegramClient(fail_on_start=ConnectionError("session 失效"))
        else:
            client = FakeTelegramClient()
        created_clients.append(client)
        return client

    config = AppConfig(
        settings=SettingsConfig(timeout=5, interval=0.0, http_retries=0),
        telegram=TelegramConfig(
            api_id=12345,
            api_hash="hash",
            accounts=[
                TelegramAccountConfig(
                    name="故障账号",
                    session_name="broken_session",
                    services=[
                        TelegramServiceConfig(name="不会阻塞", handler="_test_tg_ok", bot_username="b1"),
                    ],
                ),
                TelegramAccountConfig(
                    name="正常账号",
                    session_name="ok_session",
                    services=[
                        TelegramServiceConfig(name="崩溃服务", handler="_test_tg_boom", bot_username="b2"),
                        TelegramServiceConfig(name="正常服务", handler="_test_tg_ok", bot_username="b3"),
                        TelegramServiceConfig(name="缺失服务", handler="not_exists", bot_username="b4"),
                    ],
                ),
            ],
        ),
        external_services=[
            ExternalServiceConfig(name="外部站点A", handler="_test_http_ok"),
        ],
        notifications=NotificationsConfig(
            enabled=True,
            channels=[NotificationChannelConfig(type="_test_capture", enabled=True)],
        ),
    )

    engine = CheckinEngine(config, telegram_client_factory=tg_factory)
    report = await engine.run()

    # 1. 故障账号不影响正常账号与外部 HTTP 服务执行
    statuses = {(r.account_name, r.service_name): r.status for r in report.results}
    assert statuses[("故障账号", "账号连接")] == CheckinStatus.ERROR
    assert statuses[("正常账号", "崩溃服务")] == CheckinStatus.ERROR
    assert statuses[("正常账号", "正常服务")] == CheckinStatus.SUCCESS
    assert statuses[("正常账号", "缺失服务")] == CheckinStatus.NO_HANDLER
    assert statuses[("独立任务", "外部站点A")] == CheckinStatus.SUCCESS

    assert report.success_count == 2
    assert report.failed_count == 3

    # 2. 正常账号的客户端已及时关闭
    ok_client = created_clients[1]
    assert ok_client.started is True
    assert ok_client.stopped is True

    # 3. 推送渠道照常收到汇总报告
    assert len(_captured_reports) == 1
    assert _captured_reports[0].total_count == 5


async def test_engine_account_and_service_filters() -> None:
    config = AppConfig(
        settings=SettingsConfig(timeout=5, interval=0.0, http_retries=0),
        telegram=TelegramConfig(
            api_id=12345,
            api_hash="hash",
            accounts=[
                TelegramAccountConfig(
                    name="账号A",
                    session_name="a",
                    services=[
                        TelegramServiceConfig(name="S1", handler="_test_tg_ok", bot_username="b1"),
                        TelegramServiceConfig(name="S2", handler="_test_tg_ok", bot_username="b2"),
                    ],
                ),
            ],
        ),
        external_services=[
            ExternalServiceConfig(name="外部站点A", handler="_test_http_ok"),
        ],
        notifications=NotificationsConfig(enabled=False),
    )

    engine = CheckinEngine(config, telegram_client_factory=lambda **_kw: FakeTelegramClient())
    report = await engine.run(account_filter="账号A", service_filter="S2", send_notifications=False)

    assert len(report.results) == 1
    assert report.results[0].service_name == "S2"
