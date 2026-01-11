"""
Nebula Emby 签到处理器

签到流程：
1. 通过 Pyrogram 调用 RequestWebView 获取 Web App 认证信息
2. 从返回的 URL 中提取 tgWebAppData（initData）
3. 调用 /api/v1/tg/info 检查是否已签到
4. 如未签到，调用 /api/v1/tg/checkin 执行签到

特点：
- 使用 Telegram Mini Apps 认证
- 直接调用 HTTP API 完成签到
- 无需验证码
"""
import logging
from typing import Optional
from urllib.parse import unquote

import httpx
from pyrogram.raw import functions

from ..base_handler import BaseSigninHandler
from ..registry import register_handler
from ..result import SigninResult, SigninStatus


logger = logging.getLogger(__name__)


@register_handler("nebula")
class NebulaHandler(BaseSigninHandler):
    """
    Nebula Emby 签到处理器
    
    机器人: @Nebula_Account_bot
    命令: /start
    验证方式: Mini Apps + HTTP API
    """
    
    # Web App 配置
    WEB_APP_URL = "https://web.nebula-media.org"
    API_BASE = "https://web.nebula-media.org"
    
    # API 端点
    CHECKIN_ENDPOINT = "/api/v1/tg/checkin"
    INFO_ENDPOINT = "/api/v1/tg/info"
    
    async def signin(self) -> SigninResult:
        """执行签到流程"""
        
        try:
            # 1. 获取 Web App 认证数据
            self.logger.info("正在获取 Web App 认证信息...")
            init_data = await self._get_web_app_init_data()
            
            if not init_data:
                return self.error("无法获取 Web App 认证信息")
            
            self.logger.debug(f"获取到 initData: {init_data[:50]}...")
            
            # 2. 检查是否已签到
            self.logger.info("检查签到状态...")
            info = await self._get_user_info(init_data)
            
            if info is None:
                return self.error("无法获取用户信息")
            
            if info.get("has_check_in", False):
                # 已签到
                balance = info.get("balance", 0)
                next_checkin = info.get("next_check_in", "")
                self.logger.info(f"今日已签到，当前牛币: {balance}，下次签到时间: {next_checkin}")
                return self.already_signed(
                    message=f"今日已签到，当前牛币: {balance}，下次签到时间: {next_checkin}"
                )
            
            # 记录当前用户信息
            self.logger.info(f"当前牛币余额: {info.get('balance', 0)}")
            
            # 3. 执行签到
            self.logger.info("正在签到...")
            result = await self._do_checkin(init_data)
            
            if result is None:
                return self.error("签到请求失败")
            
            if result.get("code") == 200:
                # 签到成功
                coin = result.get("data", {}).get("coin", 0)
                # 再次获取用户信息以获得最新余额
                new_info = await self._get_user_info(init_data)
                balance = new_info.get("balance", 0) if new_info else 0
                
                self.logger.info(f"签到成功! 获得 {coin} 牛币，当前余额: {balance}")
                
                return self.success(
                    message=f"签到成功，获得 {coin} 牛币，当前余额: {balance}",
                    points_earned=coin,
                    total_points=balance,
                )
            else:
                # 签到失败
                error_msg = result.get("message", "未知错误")
                self.logger.warning(f"签到失败: {error_msg}")
                if "Failed to check in" in error_msg:
                    # 可能是已签到
                    return self.already_signed(message="今日已签到")
                return self.failed(message=error_msg, error=error_msg)
                
        except Exception as e:
            self.logger.exception("签到过程发生异常")
            return self.error(str(e))
    
    async def _get_web_app_init_data(self) -> Optional[str]:
        """
        通过 Pyrogram 获取 Web App 的 initData
        
        Returns:
            initData 字符串，用于 X-Initdata 请求头
        """
        try:
            # 解析 bot 用户信息
            bot_peer = await self.client.client.resolve_peer(self.bot_username)
            
            # 调用 RequestWebView 获取 Web App URL
            result = await self.client.client.invoke(
                functions.messages.RequestWebView(
                    peer=bot_peer,
                    bot=bot_peer,
                    platform="tdesktop",
                    url=self.WEB_APP_URL,
                    from_bot_menu=True,
                )
            )
            
            if not result or not hasattr(result, 'url'):
                self.logger.error("RequestWebView 返回结果无效")
                return None
            
            # 从返回的 URL 中提取 tgWebAppData
            # URL 格式: https://web.nebula-media.org/#tgWebAppData=...&tgWebAppVersion=...
            url = result.url
            self.logger.debug(f"Web App URL: {url}")
            
            # 解析 URL fragment
            if '#' in url:
                fragment = url.split('#', 1)[1]
                params = {}
                for part in fragment.split('&'):
                    if '=' in part:
                        key, value = part.split('=', 1)
                        params[key] = unquote(value)
                
                init_data = params.get('tgWebAppData', '')
                if init_data:
                    return init_data
            
            self.logger.error("无法从 URL 中提取 tgWebAppData")
            return None
            
        except Exception as e:
            self.logger.error(f"获取 Web App 认证信息失败: {e}")
            return None
    
    async def _get_user_info(self, init_data: str) -> Optional[dict]:
        """
        获取用户信息
        
        Args:
            init_data: Web App 认证数据
            
        Returns:
            用户信息字典，包含 has_check_in, balance 等字段
        """
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.get(
                    f"{self.API_BASE}{self.INFO_ENDPOINT}",
                    headers={
                        "X-Initdata": init_data,
                        "Accept": "application/json",
                        "Referer": f"{self.WEB_APP_URL}/",
                        "Origin": self.WEB_APP_URL,
                    }
                )
                
                if response.status_code == 200:
                    result = response.json()
                    if result.get("code") == 200:
                        return result.get("data", {})
                    else:
                        self.logger.error(f"获取用户信息失败: {result.get('message')}")
                else:
                    self.logger.error(f"获取用户信息失败: HTTP {response.status_code}")
                
                return None
                
        except Exception as e:
            self.logger.error(f"获取用户信息异常: {e}")
            return None
    
    async def _do_checkin(self, init_data: str) -> Optional[dict]:
        """
        执行签到
        
        Args:
            init_data: Web App 认证数据
            
        Returns:
            签到响应，包含 code, message, data 字段
        """
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(
                    f"{self.API_BASE}{self.CHECKIN_ENDPOINT}",
                    headers={
                        "X-Initdata": init_data,
                        "Accept": "application/json",
                        "Referer": f"{self.WEB_APP_URL}/",
                        "Origin": self.WEB_APP_URL,
                        "Content-Length": "0",
                    }
                )
                
                result = response.json()
                self.logger.info(f"签到响应: {result}")
                return result
                
        except Exception as e:
            self.logger.error(f"签到请求异常: {e}")
            return None
