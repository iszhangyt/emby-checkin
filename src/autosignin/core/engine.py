"""
统一签到调度引擎

职责：
1. 自动发现并加载全部服务处理器与通知渠道插件；
2. 统一编排 Telegram 账号下的服务与独立外部 HTTP/Web 服务；
3. 严格执行账号级与服务级异常隔离，确保局部失败不阻断全局执行与结果推送；
4. 按账号使用 async with 及时关闭 Telegram 连接，杜绝连接泄漏。
"""
import asyncio
import logging
from typing import Callable, Optional

from ..clients.telegram import TelegramClientWrapper
from ..core.config import (
    AppConfig,
    ExternalServiceConfig,
    TelegramAccountConfig,
    TelegramConfig,
    TelegramServiceConfig,
)
from ..core.http_client import RetryAsyncClient
from ..core.registry import discover_plugins, get_notifier_class, get_service_handler
from ..core.result import CheckinReport, CheckinResult, CheckinStatus
from ..flows.base import BaseHttpHandler, BaseTelegramHandler
from ..providers.captcha import create_captcha_solver
from ..providers.vision import create_vision_recognizer

logger = logging.getLogger(__name__)


class CheckinEngine:
    """跨通道统一签到调度引擎"""

    def __init__(
        self,
        config: AppConfig,
        *,
        telegram_client_factory: Optional[Callable[..., TelegramClientWrapper]] = None,
        http_client_factory: Optional[Callable[..., RetryAsyncClient]] = None,
    ):
        self.config = config
        self._tg_client_factory = telegram_client_factory or TelegramClientWrapper
        self._http_client_factory = http_client_factory or RetryAsyncClient

    async def run(
        self,
        *,
        account_filter: Optional[str] = None,
        service_filter: Optional[str] = None,
        send_notifications: bool = True,
    ) -> CheckinReport:
        """
        执行一轮完整的签到流程并在结束后汇总推送报告

        Args:
            account_filter: 可选账号名过滤（仅执行名称匹配的 Telegram 账号）
            service_filter: 可选服务名/处理器名过滤（仅执行匹配的服务）
            send_notifications: 是否在执行完成后推送通知
        """
        discover_plugins()
        report = CheckinReport()

        # 1 & 2. Telegram 通道与外部 HTTP 通道并行执行（各自持有独立 HTTP 连接池），
        # 通道内部保持串行；结束后按固定顺序（先 Telegram 后外部 HTTP）合并写入报告。
        run_tg = self.config.telegram is not None
        # 若用户明确指定了 --account 过滤，则跳过不归属该账号的外部任务
        run_ext = not account_filter and bool(self.config.external_services)

        tg_results: list[CheckinResult] = []
        ext_results: list[CheckinResult] = []

        if run_tg and run_ext:
            assert self.config.telegram is not None
            tg_results, ext_results = await asyncio.gather(
                self._run_telegram_accounts(
                    self.config.telegram,
                    account_filter=account_filter,
                    service_filter=service_filter,
                ),
                self._run_external_services(
                    self.config.external_services,
                    service_filter=service_filter,
                ),
            )
        elif run_tg:
            assert self.config.telegram is not None
            tg_results = await self._run_telegram_accounts(
                self.config.telegram,
                account_filter=account_filter,
                service_filter=service_filter,
            )
        elif run_ext:
            ext_results = await self._run_external_services(
                self.config.external_services,
                service_filter=service_filter,
            )

        for item in tg_results:
            report.add_result(item)
        for item in ext_results:
            report.add_result(item)

        report.finalize()

        # 3. 推送汇总报告（单渠道异常相互隔离）
        if send_notifications and self.config.notifications.enabled and report.results:
            await self._dispatch_notifications(report)

        return report

    async def _run_telegram_accounts(
        self,
        tg_config: TelegramConfig,
        *,
        account_filter: Optional[str],
        service_filter: Optional[str],
    ) -> list[CheckinResult]:
        pending: list[tuple[TelegramAccountConfig, list[TelegramServiceConfig]]] = []
        for account in tg_config.accounts:
            if not account.enabled:
                logger.info("跳过已禁用的 Telegram 账号: %s", account.name)
                continue
            if account_filter and account.name != account_filter:
                continue

            active_services = [
                srv
                for srv in account.services
                if srv.enabled and self._match_service_filter(srv.name, srv.handler, service_filter)
            ]
            if not active_services:
                logger.info("账号 %s 没有匹配且启用的签到服务，跳过登录", account.name)
                continue
            pending.append((account, active_services))

        if not pending:
            return []

        results: list[CheckinResult] = []
        async with self._http_client_factory(
            timeout=float(self.config.settings.timeout),
            max_retries=self.config.settings.http_retries,
        ) as shared_http:
            for account, active_services in pending:
                await self._process_single_account(
                    tg_config=tg_config,
                    account=account,
                    services=active_services,
                    shared_http=shared_http,
                    results=results,
                )
        return results

    async def _process_single_account(
        self,
        *,
        tg_config: TelegramConfig,
        account: TelegramAccountConfig,
        services: list[TelegramServiceConfig],
        shared_http: RetryAsyncClient,
        results: list[CheckinResult],
    ) -> None:
        """处理单个 Telegram 账号：异常完全隔离，退出即释放客户端连接"""
        logger.info("开始处理 Telegram 账号: %s", account.name)
        client = self._tg_client_factory(
            session_name=account.session_name,
            api_id=tg_config.api_id,
            api_hash=tg_config.api_hash,
            phone=account.phone,
            workdir=tg_config.session_dir,
        )

        try:
            async with client:
                for idx, srv in enumerate(services):
                    result = await self._execute_telegram_service(
                        client=client,
                        account=account,
                        service=srv,
                        shared_http=shared_http,
                    )
                    results.append(result)

                    is_last = idx == len(services) - 1
                    if not is_last and self.config.settings.interval > 0:
                        await asyncio.sleep(self.config.settings.interval)
        except Exception as exc:
            logger.exception("Telegram 账号 '%s' 启动或运行异常，已隔离并继续后续任务", account.name)
            results.append(
                CheckinResult(
                    status=CheckinStatus.ERROR,
                    service_name="账号连接",
                    account_name=account.name,
                    channel="telegram",
                    error=f"账号初始化/连接失败: {exc}",
                )
            )

    async def _execute_telegram_service(
        self,
        *,
        client: TelegramClientWrapper,
        account: TelegramAccountConfig,
        service: TelegramServiceConfig,
        shared_http: RetryAsyncClient,
    ) -> CheckinResult:
        handler_cls = get_service_handler(service.handler, expected_channel="telegram")
        if handler_cls is None or not issubclass(handler_cls, BaseTelegramHandler):
            logger.warning("未找到 Telegram 服务处理器: %s", service.handler)
            return CheckinResult(
                status=CheckinStatus.NO_HANDLER,
                service_name=service.name,
                account_name=account.name,
                channel="telegram",
                error=f"未找到匹配的 Telegram 处理器: {service.handler}",
            )

        try:
            ai_cfg = self.config.resolve_ai_config(service.options)
            vision = create_vision_recognizer(
                ai_cfg,
                fallback_timeout=self.config.settings.timeout,
                max_retries=self.config.settings.http_retries,
            )
            captcha_cfg = self.config.resolve_captcha_config(service.options)
            captcha_solver = create_captcha_solver(captcha_cfg, http_client=shared_http)
            session = client.open_bot_session(
                service.bot_username,
                default_timeout=self.config.settings.timeout,
            )
            handler = handler_cls(
                session=session,
                service_config=service,
                account_name=account.name,
                vision=vision,
                captcha_solver=captcha_solver,
                http_client=shared_http,
                timeout=self.config.settings.timeout,
            )

            logger.info("开始签到 [Telegram]: %s (@%s)", service.name, service.bot_username)
            result = await handler.run()
            self._log_result(result)
            return result
        except Exception as exc:
            logger.exception("服务 '%s' 执行发生未捕获异常", service.name)
            return CheckinResult(
                status=CheckinStatus.ERROR,
                service_name=service.name,
                account_name=account.name,
                channel="telegram",
                error=str(exc),
            )

    async def _run_external_services(
        self,
        services: list[ExternalServiceConfig],
        *,
        service_filter: Optional[str],
    ) -> list[CheckinResult]:
        active = [
            srv
            for srv in services
            if srv.enabled and self._match_service_filter(srv.name, srv.handler, service_filter)
        ]
        if not active:
            return []

        results: list[CheckinResult] = []
        async with self._http_client_factory(
            timeout=float(self.config.settings.timeout),
            max_retries=self.config.settings.http_retries,
        ) as shared_http:
            for idx, service in enumerate(active):
                result = await self._execute_http_service(service=service, shared_http=shared_http)
                results.append(result)

                is_last = idx == len(active) - 1
                if not is_last and self.config.settings.interval > 0:
                    await asyncio.sleep(self.config.settings.interval)
        return results

    async def _execute_http_service(
        self,
        *,
        service: ExternalServiceConfig,
        shared_http: RetryAsyncClient,
    ) -> CheckinResult:
        handler_cls = get_service_handler(service.handler, expected_channel="http")
        if handler_cls is None or not issubclass(handler_cls, BaseHttpHandler):
            logger.warning("未找到外部 HTTP 服务处理器: %s", service.handler)
            return CheckinResult(
                status=CheckinStatus.NO_HANDLER,
                service_name=service.name,
                account_name="独立任务",
                channel="http",
                error=f"未找到匹配的 HTTP 处理器: {service.handler}",
            )

        try:
            captcha_cfg = self.config.resolve_captcha_config(service.options)
            captcha_solver = create_captcha_solver(captcha_cfg, http_client=shared_http)
            handler = handler_cls(
                service_config=service,
                http_client=shared_http,
                captcha_solver=captcha_solver,
                timeout=self.config.settings.timeout,
            )
            logger.info("开始签到 [HTTP]: %s", service.name)
            result = await handler.run()
            self._log_result(result)
            return result
        except Exception as exc:
            logger.exception("外部服务 '%s' 执行发生未捕获异常", service.name)
            return CheckinResult(
                status=CheckinStatus.ERROR,
                service_name=service.name,
                account_name="独立任务",
                channel="http",
                error=str(exc),
            )

    async def _dispatch_notifications(self, report: CheckinReport) -> None:
        for channel_cfg in self.config.notifications.channels:
            if not channel_cfg.enabled:
                continue
            notifier_cls = get_notifier_class(channel_cfg.type)
            if notifier_cls is None:
                logger.warning("未找到已注册的通知渠道类型: %s", channel_cfg.type)
                continue
            try:
                notifier = notifier_cls(
                    channel_cfg,
                    timeout=self.config.settings.timeout,
                    max_retries=self.config.settings.http_retries,
                )
                await notifier.send(report)
            except Exception as exc:
                logger.error("通知渠道 '%s' 推送发生异常: %s", channel_cfg.type, exc)

    @staticmethod
    def _match_service_filter(
        name: str,
        handler: str,
        service_filter: Optional[str],
    ) -> bool:
        if not service_filter:
            return True
        target = service_filter.strip()
        return name == target or handler == target

    @staticmethod
    def _log_result(result: CheckinResult) -> None:
        raw_preview = " ".join(result.message.split()) if result.message else ""
        if result.is_success:
            if raw_preview:
                logger.info(
                    "签到完成: %s -> %s | 原始响应: %s",
                    result.service_name,
                    result.status_label,
                    raw_preview[:200],
                )
            else:
                logger.info("签到完成: %s -> %s", result.service_name, result.status_label)
        else:
            detail = result.error or ""
            if raw_preview and raw_preview != detail:
                logger.warning(
                    "签到未成功: %s -> [%s] %s | 原始响应: %s",
                    result.service_name,
                    result.status_label,
                    detail,
                    raw_preview[:200],
                )
            else:
                logger.warning(
                    "签到未成功: %s -> [%s] %s",
                    result.service_name,
                    result.status_label,
                    detail or raw_preview[:200],
                )
