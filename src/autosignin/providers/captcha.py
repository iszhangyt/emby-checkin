"""
通用打码与反爬挑战求解抽象层

将各打码服务商（2Captcha、NSLSolver 等）统一收敛为 CaptchaSolver 抽象接口，
使上层签到处理器完全与具体打码厂商解耦，后续新增厂商只需新增实现并在工厂注册。
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

from ..core.config import CaptchaSolverConfig
from ..core.http_client import RetryAsyncClient


class CaptchaSolverError(RuntimeError):
    """打码服务调用异常基类"""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        error_code: Optional[str] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


class CaptchaAuthError(CaptchaSolverError):
    """API Key 无效或缺失"""


class CaptchaBalanceError(CaptchaSolverError):
    """打码账户余额不足"""


class CaptchaForbiddenError(CaptchaSolverError):
    """无权调用该验证类型或触发 IP/额度限制"""


class CaptchaRateLimitError(CaptchaSolverError):
    """触发频控或服务商队列已满"""


class CaptchaBackendError(CaptchaSolverError):
    """打码服务商后端暂不可用"""


class CaptchaSolveError(CaptchaSolverError):
    """请求参数错误或验证码无法求解"""


class CaptchaTimeoutError(CaptchaSolverError):
    """求解超时"""


@dataclass(frozen=True)
class TurnstileSolution:
    """Cloudflare Turnstile 求解结果"""

    token: str
    user_agent: str = ""
    cost: float = 0.0
    solve_time_ms: Optional[int] = None
    type: str = "turnstile"


@dataclass(frozen=True)
class HCaptchaSolution:
    """hCaptcha 求解结果"""

    token: str
    user_agent: str = ""
    cost: float = 0.0
    solve_time_ms: Optional[int] = None
    type: str = "hcaptcha"


@dataclass(frozen=True)
class ChallengeSolution:
    """Cloudflare 全页质询求解结果"""

    cookies: dict[str, str]
    user_agent: str
    token: Optional[str] = None
    cost: float = 0.0
    type: str = "challenge"

    @property
    def cf_clearance(self) -> Optional[str]:
        return self.cookies.get("cf_clearance")


@dataclass(frozen=True)
class BalanceInfo:
    """打码平台账户余额信息"""

    balance: float
    currency: str = "USD"
    extra: dict[str, Any] = field(default_factory=dict)


class CaptchaSolver(ABC):
    """通用打码服务异步客户端抽象基类"""

    provider_name: str = "generic"
    supports_challenge: bool = False
    supports_hcaptcha: bool = False
    proxy: str = ""

    @abstractmethod
    async def solve_turnstile(
        self,
        site_key: str,
        url: str,
        *,
        action: Optional[str] = None,
        cdata: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> TurnstileSolution:
        """求解 Cloudflare Turnstile，返回一次性 token"""

    async def solve_hcaptcha(
        self,
        site_key: str,
        url: str,
        *,
        is_invisible: bool = False,
        enterprise_payload: Optional[dict[str, Any]] = None,
        user_agent: Optional[str] = None,
    ) -> HCaptchaSolution:
        """求解 hCaptcha，返回一次性 token（仅支持该能力的厂商覆写）"""
        raise CaptchaForbiddenError(
            f"当前打码服务 ({self.provider_name}) 不支持 hCaptcha 求解，请更换支持 hCaptcha 的打码商"
        )

    async def solve_challenge(
        self,
        url: str,
        *,
        proxy: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> ChallengeSolution:
        """求解 Cloudflare 全页 5 秒盾（仅支持该能力的厂商覆写）"""
        raise CaptchaSolveError(f"当前打码服务 ({self.provider_name}) 不支持全页 Cloudflare Challenge 求解")

    @abstractmethod
    async def get_balance(self) -> BalanceInfo:
        """查询当前 API Key 账户余额"""


def create_captcha_solver(
    config: CaptchaSolverConfig,
    *,
    http_client: Optional[RetryAsyncClient] = None,
) -> Optional[CaptchaSolver]:
    """根据统一配置按 provider 名称构建对应的异步打码客户端；未配置 api_key 时返回 None"""
    if not config.api_key:
        return None

    provider = config.provider.strip().lower()
    if provider == "2captcha":
        from .twocaptcha import TwoCaptchaClient

        return TwoCaptchaClient(
            api_key=config.api_key,
            base_url=config.effective_base_url(),
            timeout=config.timeout,
            poll_interval=config.poll_interval,
            max_retries=config.max_retries,
            proxy=config.proxy,
            http_client=http_client,
        )

    if provider == "nslsolver":
        from .nslsolver import NSLSolverClient

        return NSLSolverClient(
            api_key=config.api_key,
            base_url=config.effective_base_url(),
            timeout=config.timeout,
            max_retries=config.max_retries,
            proxy=config.proxy,
            http_client=http_client,
        )

    raise ValueError(f"不支持的打码服务提供商: {config.provider}")
