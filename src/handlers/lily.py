"""
Lily Emby 签到处理器

签到流程：
1. 发送 /start 命令调出面板
2. 点击"签到"按钮
3. 直接签到成功（无验证码）
4. 成功后原消息被删除，机器人发送新的成功消息

注意：
- 无权签到时会通过回调弹窗提示"您无权签到"
- 已签到时会通过回调弹窗提示"您今天已经签到过了"
"""
import asyncio
import logging
import re
from typing import Optional

from pyrogram.types import Message
from pyrogram.errors import BadRequest

from ..base_handler import BaseSigninHandler
from ..registry import register_handler
from ..result import SigninResult, SigninStatus


logger = logging.getLogger(__name__)


@register_handler("lily")
class LilyHandler(BaseSigninHandler):
    """
    Lily Emby 签到处理器
    
    机器人: @lilyembybot
    命令: /start
    验证方式: 无验证码，直接签到
    """
    
    SIGNIN_COMMAND = "/start"
    SIGNIN_BUTTON_TEXT = "签到"
    
    # 签到成功消息模式
    SUCCESS_PATTERNS = [
        r"签到成功",
        r"当前持有.*金币",
    ]
    
    # 已签到消息模式（回调弹窗）
    ALREADY_SIGNED_PATTERNS = [
        r"已经签到",
        r"今天已经签到过了",
    ]
    
    # 无权签到模式（回调弹窗）
    NO_PERMISSION_PATTERNS = [
        r"无权签到",
        r"您无权",
    ]
    
    async def signin(self) -> SigninResult:
        """执行签到流程"""
        
        try:
            # 1. 发送命令调出面板
            self.logger.info(f"发送命令: {self.SIGNIN_COMMAND}")
            await self.send_command(self.SIGNIN_COMMAND)
            
            await asyncio.sleep(2)
            
            # 获取面板消息
            panel_msg = await self._get_panel_message()
            if not panel_msg:
                return self.error("未找到签到面板消息")
            
            # 2. 查找签到按钮
            signin_button = self.find_button_by_text(
                panel_msg,
                self.SIGNIN_BUTTON_TEXT,
                partial_match=True
            )
            
            if not signin_button:
                # 检查是否已经签到或其他状态
                text = panel_msg.text or panel_msg.caption or ""
                if self._check_success(text):
                    return self._parse_success(text)
                return self.error(f"未找到签到按钮: {self.SIGNIN_BUTTON_TEXT}")
            
            self.logger.info(f"点击按钮: {signin_button.text}")
            
            # 3. 点击签到按钮（需要等待回调响应以检测弹窗）
            panel_msg_id = panel_msg.id
            try:
                callback_response = await self.client.click_inline_button(
                    self.bot_username,
                    panel_msg.id,
                    signin_button.callback_data,
                    timeout=self.timeout,
                    wait_response=True,  # 需要等待回调响应以获取弹窗
                )
                
                # 检查回调响应（弹窗消息）
                if callback_response:
                    self.logger.info(f"回调响应: {callback_response}")
                    
                    # 检查是否无权签到
                    if self._check_no_permission(callback_response):
                        return self.failed(
                            message=callback_response,
                            error="无权签到"
                        )
                    
                    # 检查是否已签到
                    if self._check_already_signed(callback_response):
                        return self.already_signed(message=callback_response)
                        
            except BadRequest as e:
                # 可能消息已被删除（签到成功时会删除原消息）
                self.logger.debug(f"点击按钮时出现异常（可能是消息被删除，签到成功）: {e}")
            
            # 4. 等待签到结果
            # 签到成功时原消息会被删除，机器人会发送新消息
            await asyncio.sleep(2)
            
            # 获取最新消息
            result_msg = await self._get_latest_bot_message()
            
            if result_msg:
                text = result_msg.text or result_msg.caption or ""
                
                if self._check_success(text):
                    return self._parse_success(text)
                elif self._check_already_signed(text):
                    return self.already_signed(message=text)
            
            # 检查原消息是否还存在（如果被删除说明签到成功）
            try:
                old_msg = await self.client.get_message(self.bot_username, panel_msg_id)
                if old_msg is None:
                    # 消息被删除，可能签到成功
                    return self.success(message="签到完成")
            except:
                pass
            
            # 如果没有新消息，返回成功（假设签到完成）
            return self.success(message="签到完成")
                
        except Exception as e:
            self.logger.exception("签到过程发生异常")
            return self.error(str(e))
    
    async def _get_panel_message(self) -> Optional[Message]:
        """获取签到面板消息（包含签到按钮的消息）"""
        try:
            async for msg in self.client.client.get_chat_history(
                self.bot_username, limit=5
            ):
                if msg.reply_markup:
                    # 检查是否有签到按钮
                    for row in msg.reply_markup.inline_keyboard:
                        for button in row:
                            if self.SIGNIN_BUTTON_TEXT in button.text:
                                return msg
            
            # 如果没找到带签到按钮的消息，返回最新消息
            async for msg in self.client.client.get_chat_history(
                self.bot_username, limit=1
            ):
                return msg
            
            return None
        except Exception as e:
            self.logger.error(f"获取面板消息失败: {e}")
            return None
    
    async def _get_latest_bot_message(self) -> Optional[Message]:
        """获取最新的机器人消息"""
        try:
            async for msg in self.client.client.get_chat_history(
                self.bot_username, limit=5
            ):
                if msg.from_user and msg.from_user.is_bot:
                    return msg
            return None
        except Exception as e:
            self.logger.error(f"获取消息失败: {e}")
            return None
    
    def _check_success(self, text: str) -> bool:
        """检查是否签到成功"""
        for pattern in self.SUCCESS_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _check_already_signed(self, text: str) -> bool:
        """检查是否已签到"""
        for pattern in self.ALREADY_SIGNED_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _check_no_permission(self, text: str) -> bool:
        """检查是否无权签到"""
        for pattern in self.NO_PERMISSION_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _parse_success(self, text: str) -> SigninResult:
        """解析签到成功消息"""
        earned = None
        total = None
        
        # "签到成功 | 1 金币" -> 获得 1 金币
        match = re.search(r"签到成功.*?(\d+)\s*金币", text)
        if match:
            earned = int(match.group(1))
        
        # "当前持有 | 2127 金币" -> 总共 2127 金币
        match = re.search(r"当前持有.*?(\d+)\s*金币", text)
        if match:
            total = int(match.group(1))
        
        self.logger.info(f"签到成功! 获得: {earned} 金币, 总计: {total} 金币")
        
        return self.success(
            message=text,
            points_earned=earned,
            total_points=total,
        )
