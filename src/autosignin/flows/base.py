"""
签到处理器抽象基类定义

架构层次：
- BaseCheckinHandler：跨通道通用顶层基类（统一结果构造、生命周期钩子与异常兜底）；
- BaseTelegramHandler：Telegram 生态处理器基类（注入 BotSession 与可选 VisionRecognizer，自动标已读）；
- BaseHttpHandler：独立外部 HTTP/Web 处理器基类（注入共享 RetryAsyncClient，不依赖 Telegram 账号）。
"""
import logging
from abc import ABC, abstractmethod
from typing import Any, Optional

from ..clients.telegram import BotSession
from ..core.config import ExternalServiceConfig, TelegramServiceConfig
from ..core.http_client import RetryAsyncClient
from ..core.matcher import truncate_text
from ..core.result import CheckinResult, CheckinStatus
from ..providers.captcha import CaptchaSolver
from ..providers.vision import VisionRecognizer


class BaseCheckinHandler(ABC):
    """通用签到处理器顶层抽象基类"""

    channel: str = "generic"
    points_unit: str = "积分"

    def __init__(
        self,
        service_name: str,
        account_name: str,
        *,
        options: Optional[dict[str, Any]] = None,
        timeout: int = 30,
    ):
        self.service_name = service_name
        self.account_name = account_name
        self.options = options or {}
        self.timeout = timeout
        self.logger = logging.getLogger(f"{__name__}.{self.__class__.__name__}")

    @abstractmethod
    async def checkin(self) -> CheckinResult:
        """子类实现具体签到流程"""

    async def run(self) -> CheckinResult:
        """统一执行入口，子类可覆盖前后置钩子"""
        return await self.checkin()

    # ========== 结果构造快捷方法 ==========

    def make_result(
        self,
        status: CheckinStatus,
        *,
        message: str = "",
        points_earned: Optional[int | float] = None,
        total_points: Optional[int | float] = None,
        extra_info: Optional[dict[str, str]] = None,
        error: Optional[str] = None,
    ) -> CheckinResult:
        return CheckinResult(
            status=status,
            service_name=self.service_name,
            account_name=self.account_name,
            channel=self.channel,
            message=message,
            points_earned=points_earned,
            total_points=total_points,
            points_unit=self.points_unit,
            extra_info=dict(extra_info) if extra_info else {},
            error=error,
        )

    def success(
        self,
        message: str = "",
        *,
        points_earned: Optional[int | float] = None,
        total_points: Optional[int | float] = None,
        extra_info: Optional[dict[str, str]] = None,
    ) -> CheckinResult:
        return self.make_result(
            CheckinStatus.SUCCESS,
            message=message,
            points_earned=points_earned,
            total_points=total_points,
            extra_info=extra_info,
        )

    def already_signed(
        self,
        message: str = "",
        *,
        total_points: Optional[int | float] = None,
        extra_info: Optional[dict[str, str]] = None,
    ) -> CheckinResult:
        return self.make_result(
            CheckinStatus.ALREADY_SIGNED,
            message=message,
            total_points=total_points,
            extra_info=extra_info,
        )

    def failed(self, message: str = "", *, error: Optional[str] = None) -> CheckinResult:
        return self.make_result(
            CheckinStatus.FAILED,
            message=message,
            error=error,
        )

    def error(self, error: str, *, message: str = "") -> CheckinResult:
        return self.make_result(
            CheckinStatus.ERROR,
            message=message,
            error=error,
        )

    def timeout_result(self, detail: Optional[str] = None) -> CheckinResult:
        return self.make_result(
            CheckinStatus.TIMEOUT,
            error=detail or f"等待响应超时 ({self.timeout}s)",
        )

    def unknown(self, raw_text: str, *, reason: str = "无法匹配已知签到结果模式") -> CheckinResult:
        """收到非预期响应时明确返回 UNKNOWN，严禁兜底报成功"""
        snippet = truncate_text(raw_text, 200) if raw_text else ""
        return self.make_result(
            CheckinStatus.UNKNOWN,
            message=snippet,
            error=reason,
        )


class BaseTelegramHandler(BaseCheckinHandler, ABC):
    """Telegram 生态签到处理器基类"""

    channel: str = "telegram"
    mark_read_on_finish: bool = True

    def __init__(
        self,
        session: BotSession,
        service_config: TelegramServiceConfig,
        account_name: str,
        *,
        vision: Optional[VisionRecognizer] = None,
        captcha_solver: Optional[CaptchaSolver] = None,
        nslsolver: Optional[CaptchaSolver] = None,
        http_client: Optional[RetryAsyncClient] = None,
        timeout: int = 30,
    ):
        super().__init__(
            service_name=service_config.name,
            account_name=account_name,
            options=service_config.options,
            timeout=timeout,
        )
        self.session = session
        self.service_config = service_config
        self.vision = vision
        self.captcha_solver = captcha_solver or nslsolver
        self.nslsolver = self.captcha_solver
        self.http = http_client or RetryAsyncClient(timeout=timeout)

    @property
    def bot_username(self) -> str:
        return self.service_config.bot_username

    async def post_checkin_enrich(self, result: CheckinResult) -> CheckinResult:
        """
        签到成功/已签到后的可选信息补全钩子（默认原样返回）

        子类可覆盖此方法执行低成本只读查询（如 /myinfo），补充 total_points 或 extra_info。
        钩子内任何异常都会在 run() 中被安全隔离，绝不会影响主签到结果。
        """
        return result

    async def run(self) -> CheckinResult:
        """签到前捕获水位线，签到成功后按需执行信息补全，最后统一标记已读"""
        await self.session.capture_watermark()
        try:
            result = await self.checkin()
            if result.is_success:
                try:
                    result = await self.post_checkin_enrich(result)
                except Exception as exc:
                    self.logger.warning(
                        "签到后置信息补查失败（已静默降级，不影响主签到结果）: %s",
                        exc,
                    )
            return result
        finally:
            if self.mark_read_on_finish:
                try:
                    await self.session.mark_as_read()
                except Exception as exc:
                    self.logger.debug("标记已读时忽略异常: %s", exc)


class BaseHttpHandler(BaseCheckinHandler, ABC):
    """独立于 Telegram 的外部 HTTP/Web 签到处理器基类"""

    channel: str = "http"

    def __init__(
        self,
        service_config: ExternalServiceConfig,
        http_client: RetryAsyncClient,
        *,
        account_name: str = "独立任务",
        captcha_solver: Optional[CaptchaSolver] = None,
        nslsolver: Optional[CaptchaSolver] = None,
        timeout: int = 30,
    ):
        super().__init__(
            service_name=service_config.name,
            account_name=account_name,
            options=service_config.options,
            timeout=timeout,
        )
        self.service_config = service_config
        self.http = http_client
        self.captcha_solver = captcha_solver or nslsolver
        self.nslsolver = self.captcha_solver
