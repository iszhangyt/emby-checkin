"""
签到结果推送模块

使用 Telegram Bot 发送签到结果通知。
"""
import logging
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from .config import NotificationConfig
    from .result import SigninReport


logger = logging.getLogger(__name__)


class BotNotifier:
    """
    使用 Telegram Bot 发送签到结果
    
    通过 Bot Token 直接调用 Telegram Bot API 发送消息，
    不依赖用户账号的登录状态。
    """
    
    TELEGRAM_API_BASE = "https://api.telegram.org"
    
    def __init__(self, config: "NotificationConfig"):
        """
        初始化推送器
        
        Args:
            config: 通知配置（需要包含 bot_token 和 target）
        """
        self.config = config
        self.bot_token = config.bot_token
        self.target = config.target
    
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
        
        if not self.bot_token:
            logger.warning("未配置 Bot Token，无法发送推送")
            return False
        
        if not self.target:
            logger.warning("未配置推送目标，无法发送推送")
            return False
        
        try:
            message = report.to_message()
            
            logger.info(f"正在发送签到报告到: {self.target}")
            
            url = f"{self.TELEGRAM_API_BASE}/bot{self.bot_token}/sendMessage"
            
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(url, json={
                    "chat_id": self.target,
                    "text": message,
                    "parse_mode": "Markdown",
                })
                
                if response.status_code == 200:
                    result = response.json()
                    if result.get("ok"):
                        logger.info("签到报告发送成功")
                        return True
                    else:
                        logger.error(f"发送失败: {result.get('description', '未知错误')}")
                        return False
                else:
                    logger.error(f"发送失败: HTTP {response.status_code}")
                    return False
            
        except Exception as e:
            logger.error(f"发送签到报告失败: {e}")
            return False


# 保持向后兼容的别名
Notifier = BotNotifier
