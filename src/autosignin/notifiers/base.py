"""
通知推送抽象基类

新增推送渠道（如飞书、钉钉、Bark、Webhook）时，只需继承 BaseNotifier
并使用 @register_notifier("渠道名") 装饰器注册，放在 notifiers/ 目录下即可自动加载。
"""
from abc import ABC, abstractmethod

from ..core.config import NotificationChannelConfig
from ..core.result import CheckinReport


class BaseNotifier(ABC):
    """多渠道通知器抽象基类"""

    def __init__(
        self,
        config: NotificationChannelConfig,
        *,
        timeout: int = 30,
        max_retries: int = 2,
    ):
        self.config = config
        self.timeout = timeout
        self.max_retries = max_retries

    @abstractmethod
    async def send(self, report: CheckinReport) -> bool:
        """
        推送签到汇总报告

        Args:
            report: 汇总后的签到报告

        Returns:
            是否发送成功
        """
