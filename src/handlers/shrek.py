"""
Shrek Emby 签到处理器

签到流程：
1. 发送 /start 命令调出签到面板
2. 点击"签到"按钮
3. 直接签到成功（无验证码）
4. 原消息被删除，机器人发送签到成功消息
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


@register_handler("shrek")
class ShrekHandler(BaseSigninHandler):
    """
    Shrek Emby 签到处理器
    
    机器人: @shrekpublic_bot
    命令: /start
    验证方式: 无验证，直接签到
    """
    
    SIGNIN_COMMAND = "/start"
    SIGNIN_BUTTON_TEXT = "签到"
    
    # 已知的关键词模式
    SUCCESS_PATTERNS = [
        r"签到成功",
        r"(\d+)\s*花币",
    ]
    
    ALREADY_SIGNED_PATTERNS = [
        r"已经签到",
        r"今天已经签到过了",
    ]
    
    async def signin(self) -> SigninResult:
        """执行签到流程"""
        
        try:
            # 1. 发送命令调出签到面板
            self.logger.info(f"发送命令: {self.SIGNIN_COMMAND}")
            await self.send_command(self.SIGNIN_COMMAND)
            
            # 2. 等待机器人响应
            await asyncio.sleep(2)
            
            # 获取最新的带按钮消息
            panel_msg = await self._get_panel_message()
            
            if not panel_msg:
                return self.error("未找到签到面板消息")
            
            # 3. 查找签到按钮
            signin_button = self.find_button_by_text(
                panel_msg, 
                self.SIGNIN_BUTTON_TEXT, 
                partial_match=True
            )
            
            if not signin_button:
                # 可能没有按钮，检查是否是结果消息
                text = panel_msg.text or panel_msg.caption or ""
                if self._check_success(text):
                    return self._parse_success(text)
                elif self._check_already_signed(text):
                    return self._parse_already_signed(text)
                else:
                    return self.error(f"未找到签到按钮: {self.SIGNIN_BUTTON_TEXT}")
            
            self.logger.info(f"点击按钮: {signin_button.text}")
            
            # 4. 点击签到按钮
            try:
                callback_response = await self.client.click_inline_button(
                    self.bot_username,
                    panel_msg.id,
                    signin_button.callback_data,
                    timeout=self.timeout,
                    wait_response=True,  # 需要等待回调响应以获取已签到弹窗
                )
                
                # 检查回调响应（弹窗消息）
                if callback_response:
                    self.logger.info(f"回调响应: {callback_response}")
                    if self._check_already_signed(callback_response):
                        return self.already_signed(message=callback_response)
                        
            except BadRequest as e:
                # 可能消息已被删除，这是正常的
                self.logger.debug(f"点击按钮时出现异常（可能是消息被删除）: {e}")
            
            # 5. 等待签到结果（机器人会发送新消息）
            await asyncio.sleep(2)
            
            # 获取最新消息
            result_msg = await self._get_bot_response()
            
            if result_msg:
                text = result_msg.text or result_msg.caption or ""
                
                if self._check_success(text):
                    return self._parse_success(text)
                elif self._check_already_signed(text):
                    return self._parse_already_signed(text)
                else:
                    # 尝试解析为成功
                    if "花币" in text:
                        return self._parse_success(text)
                    return self.create_result(
                        SigninStatus.SUCCESS,
                        message=text,
                    )
            
            # 如果没有新消息，可能回调响应中已经有结果
            return self.success(message="签到完成")
                
        except Exception as e:
            self.logger.exception("签到过程发生异常")
            return self.error(str(e))
    
    async def _get_panel_message(self) -> Optional[Message]:
        """获取签到面板消息（包含签到按钮的消息）"""
        try:
            messages = []
            async for msg in self.client.client.get_chat_history(
                self.bot_username, limit=5
            ):
                messages.append(msg)
            
            # 找到包含签到按钮的消息
            for msg in messages:
                if msg.reply_markup:
                    # 检查是否有签到按钮
                    for row in msg.reply_markup.inline_keyboard:
                        for button in row:
                            if self.SIGNIN_BUTTON_TEXT in button.text:
                                return msg
            
            # 如果没找到带签到按钮的，返回最新的机器人消息
            for msg in messages:
                if msg.from_user and msg.from_user.is_bot:
                    return msg
            
            return None
        except Exception as e:
            self.logger.error(f"获取签到面板失败: {e}")
            return None
    
    async def _get_bot_response(self) -> Optional[Message]:
        """获取机器人的最新响应"""
        try:
            messages = []
            async for msg in self.client.client.get_chat_history(
                self.bot_username, limit=5
            ):
                messages.append(msg)
            
            for msg in messages:
                if msg.from_user and msg.from_user.is_bot:
                    return msg
            
            return None
        except Exception as e:
            self.logger.error(f"获取机器人响应失败: {e}")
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
    
    def _parse_success(self, text: str) -> SigninResult:
        """解析成功消息"""
        earned = None
        total = None
        
        # "签到成功 | 4 花币" -> 获得 4 花币
        match = re.search(r"签到成功[^0-9]*(\d+)\s*花币", text)
        if match:
            earned = int(match.group(1))
        
        # "当前持有 | 4 花币" -> 总共 4 花币
        match = re.search(r"当前持有[^0-9]*(\d+)\s*花币", text)
        if match:
            total = int(match.group(1))
        
        self.logger.info(f"签到成功! 获得: {earned} 花币, 总计: {total} 花币")
        
        return self.success(
            message=text,
            points_earned=earned,
            total_points=total,
        )
    
    def _parse_already_signed(self, text: str) -> SigninResult:
        """解析已签到消息"""
        return self.already_signed(message=text)
