"""
签到结果推送模块

汇总签到结果并发送通知。
"""
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .telegram_client import TelegramClientWrapper
    from .config import NotificationConfig
    from .result import SigninReport


logger = logging.getLogger(__name__)


class Notifier:
    """
    签到结果推送器
    
    将签到结果汇总并发送到指定目标。
    """
    
    def __init__(
        self,
        config: "NotificationConfig",
        client: "TelegramClientWrapper",
    ):
        """
        初始化推送器
        
        Args:
            config: 通知配置
            client: 用于发送通知的 Telegram 客户端
        """
        self.config = config
        self.client = client
    
    async def send_report(self, report: "SigninReport") -> bool:
        """
        发送签到报告
        
        Args:
            report: 签到报告
            
        Returns:
            是否发送成功
        """
        if not self.config.enabled:
            logger.info("通知推送已禁用")
            return True
        
        if self.config.method != "telegram":
            logger.warning(f"不支持的推送方式: {self.config.method}")
            return False
        
        try:
            message = report.to_message()
            target = self.config.target
            
            logger.info(f"正在发送签到报告到: {target}")
            await self.client.send_message(target, message)
            logger.info("签到报告发送成功")
            return True
            
        except Exception as e:
            logger.error(f"发送签到报告失败: {e}")
            return False
