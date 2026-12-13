"""
交互模板 4：Telegram Mini App 认证 + HTTP API 型（MiniAppApiFlow）

适用场景：
通过 Telegram RequestWebView 获取实时有效的 tgWebAppData（initData），
再直接向目标后端 REST API 发起状态查询与签到请求。
典型服务：Nebula Emby 等。
"""
from abc import ABC, abstractmethod

from ..core.result import CheckinResult
from .base import BaseTelegramHandler


class MiniAppApiFlow(BaseTelegramHandler, ABC):
    """Telegram Mini App + HTTP API 签到模板基类"""

    web_app_url: str = ""
    platform: str = "tdesktop"
    from_bot_menu: bool = True
    # Mini App 仅通过 WebView 认证，不一定会向聊天窗产生未读消息，仍允许按配置标已读
    mark_read_on_finish: bool = False

    async def checkin(self) -> CheckinResult:
        if not self.web_app_url:
            return self.error("处理器未配置 web_app_url")

        self.logger.info("正在获取 Mini App 认证数据: @%s", self.bot_username)
        init_data = await self.session.request_web_app_init_data(
            self.web_app_url,
            platform=self.platform,
            from_bot_menu=self.from_bot_menu,
        )
        if not init_data:
            return self.error("无法获取 Mini App 认证信息 (tgWebAppData)")

        return await self.checkin_with_init_data(init_data)

    @abstractmethod
    async def checkin_with_init_data(self, init_data: str) -> CheckinResult:
        """子类使用获取到的 initData 调用目标 HTTP API 完成签到"""
