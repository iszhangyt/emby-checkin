"""
Peach Emby 签到处理器

签到流程：
1. 发送 /start 命令调出面板
2. 点击"签到"按钮
3. 收到验证码图片消息，识别验证码
4. 直接发送验证码文本（不区分大小写）
5. 验证成功则签到完成

特点：
- 使用静态图片验证码
- 需要 AI 识别验证码并发送文本
- 验证码错误后可以重新签到
"""
import asyncio
import logging
import re
from typing import Optional

from pyrogram.types import Message

from ..base_handler import BaseSigninHandler
from ..registry import register_handler
from ..result import SigninResult
from ..image_recognizer import ImageRecognizer


logger = logging.getLogger(__name__)


@register_handler("peach")
class PeachHandler(BaseSigninHandler):
    """
    Peach Emby 签到处理器
    
    机器人: @peach_emby_bot
    命令: /start
    验证方式: 静态图片验证码 + 发送验证码文本
    """
    
    SIGNIN_COMMAND = "/start"
    SIGNIN_BUTTON_TEXT = "签到"
    
    # 验证码提示模式
    CAPTCHA_PROMPT_PATTERNS = [
        r"请输入验证码",
        r"验证码",
    ]
    
    # 签到成功消息模式
    SUCCESS_PATTERNS = [
        r"签到成功",
        r"获得了.*积分",
    ]
    
    # 已签到消息模式
    ALREADY_SIGNED_PATTERNS = [
        r"已经签到",
        r"今天已签到",
        r"已签到过了",
        r"今天已经签到过了",
        r"您今天已经签到过了",
    ]
    
    # 验证码错误模式
    CAPTCHA_ERROR_PATTERNS = [
        r"验证码错误",
    ]
    
    # 最大重试次数
    MAX_RETRIES = 3
    
    async def signin(self) -> SigninResult:
        """执行签到流程"""
        
        # 获取 AI 识别器配置
        ai_config = self.server_config.extra.get("ai", {})
        api_key = ai_config.get("api_key", "")
        api_base = ai_config.get("api_base", "https://api.openai.com/v1")
        model = ai_config.get("model", "gpt-4o-mini")
        
        if not api_key:
            return self.error("未配置 AI API Key，无法识别验证码")
        
        # 创建图像识别器
        recognizer = ImageRecognizer(
            api_key=api_key,
            api_base=api_base,
            model=model,
        )
        
        last_error = None
        
        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                self.logger.info(f"签到尝试 {attempt}/{self.MAX_RETRIES}")
                
                # 1. 每次尝试都发送命令调出面板（重新开始）
                self.logger.info(f"发送命令: {self.SIGNIN_COMMAND}")
                await self.send_command(self.SIGNIN_COMMAND)
                await asyncio.sleep(2)
                
                # 获取面板消息
                panel_msg = await self._get_panel_message()
                if not panel_msg:
                    last_error = "未找到签到面板消息"
                    self.logger.warning(f"尝试 {attempt}: {last_error}")
                    await asyncio.sleep(2)  # 重试前等待
                    continue
                
                # 2. 查找签到按钮
                signin_button = self.find_button_by_text(
                    panel_msg,
                    self.SIGNIN_BUTTON_TEXT,
                    partial_match=True
                )
                
                if not signin_button:
                    # 检查是否已经签到
                    text = panel_msg.text or panel_msg.caption or ""
                    if self._check_already_signed(text):
                        return self.already_signed(message=text)
                    last_error = f"未找到签到按钮: {self.SIGNIN_BUTTON_TEXT}"
                    self.logger.warning(f"尝试 {attempt}: {last_error}")
                    await asyncio.sleep(2)
                    continue
                
                self.logger.info(f"点击按钮: {signin_button.text}")
                
                # 3. 点击签到按钮
                await self.client.click_inline_button(
                    self.bot_username,
                    panel_msg.id,
                    signin_button.callback_data,
                    timeout=self.timeout,
                )
                
                await asyncio.sleep(2)
                
                # 4. 等待验证码图片消息
                captcha_msg = await self._get_captcha_message()
                
                if not captcha_msg:
                    # 可能已经签到了，检查面板消息是否被修改
                    # （重复签到时消息会被修改为"您今天已经签到过了"）
                    updated_panel = await self._get_panel_message()
                    if updated_panel:
                        text = updated_panel.text or updated_panel.caption or ""
                        if self._check_already_signed(text):
                            return self._parse_already_signed(text)
                    
                    # 也检查最新消息
                    latest_msg = await self._get_latest_bot_message()
                    if latest_msg:
                        text = latest_msg.text or latest_msg.caption or ""
                        if self._check_success(text):
                            return self._parse_success(text)
                        elif self._check_already_signed(text):
                            return self._parse_already_signed(text)
                    
                    last_error = "未收到验证码图片"
                    self.logger.warning(f"尝试 {attempt}: {last_error}")
                    await asyncio.sleep(2)
                    continue
                
                # 5. 下载并识别验证码
                self.logger.info("正在下载验证码图片...")
                
                if captcha_msg.photo:
                    media = captcha_msg.photo
                elif captcha_msg.document:
                    media = captcha_msg.document
                else:
                    last_error = "验证码消息没有图片"
                    self.logger.warning(f"尝试 {attempt}: {last_error}")
                    await asyncio.sleep(2)
                    continue
                
                photo_data = await self.client.client.download_media(media, in_memory=True)
                if not photo_data:
                    last_error = "无法下载验证码图片"
                    self.logger.warning(f"尝试 {attempt}: {last_error}")
                    await asyncio.sleep(2)
                    continue
                
                photo_bytes = bytes(photo_data.getbuffer())
                
                self.logger.info("正在识别验证码...")
                captcha_text = await self._recognize_captcha(recognizer, photo_bytes)
                
                if not captcha_text:
                    last_error = "验证码识别失败"
                    self.logger.warning(f"尝试 {attempt}: {last_error}")
                    await asyncio.sleep(2)
                    continue
                
                self.logger.info(f"识别结果: {captcha_text}")
                
                # 6. 发送验证码（直接发送文本）
                self.logger.info(f"发送验证码: {captcha_text}")
                await self.client.send_message(self.bot_username, captcha_text)
                
                await asyncio.sleep(2)
                
                # 7. 获取签到结果
                result_msg = await self._get_latest_bot_message()
                
                if result_msg:
                    text = result_msg.text or result_msg.caption or ""
                    
                    if self._check_success(text):
                        return self._parse_success(text)
                    elif self._check_captcha_error(text):
                        self.logger.warning(f"尝试 {attempt}: 验证码错误，准备重试...")
                        last_error = "验证码错误"
                        await asyncio.sleep(2)
                        continue
                    elif self._check_already_signed(text):
                        return self._parse_already_signed(text)
                
                # 如果没有匹配的模式，返回成功
                return self.success(message="签到完成")
                
            except Exception as e:
                self.logger.exception(f"签到尝试 {attempt} 发生异常")
                last_error = str(e)
                await asyncio.sleep(2)
        
        # 所有重试都失败
        return self.failed(
            message=f"签到失败，已重试 {self.MAX_RETRIES} 次",
            error=last_error or "未知错误"
        )
    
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
            return None
        except Exception as e:
            self.logger.error(f"获取面板消息失败: {e}")
            return None
    
    async def _get_captcha_message(self) -> Optional[Message]:
        """获取验证码图片消息"""
        try:
            async for msg in self.client.client.get_chat_history(
                self.bot_username, limit=5
            ):
                if msg.from_user and msg.from_user.is_bot:
                    text = msg.text or msg.caption or ""
                    # 检查是否是验证码提示消息
                    for pattern in self.CAPTCHA_PROMPT_PATTERNS:
                        if re.search(pattern, text):
                            if msg.photo or msg.document:
                                return msg
            return None
        except Exception as e:
            self.logger.error(f"获取验证码消息失败: {e}")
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
    
    async def _recognize_captcha(
        self, 
        recognizer: ImageRecognizer, 
        image_bytes: bytes
    ) -> Optional[str]:
        """识别验证码图片中的文字"""
        try:
            prompt = """这是一个验证码图片，请识别图片中的字符（字母和数字）。
只需要返回验证码内容，不需要其他解释。
验证码通常是 4-6 个字符，由字母和数字组成。
请直接返回识别到的验证码文字，不要有任何其他内容。"""
            
            result = await recognizer.recognize_image(image_bytes, prompt)
            
            if result:
                # 清理结果，只保留字母和数字
                result = re.sub(r'[^a-zA-Z0-9]', '', result)
                return result
            
            return None
            
        except Exception as e:
            self.logger.error(f"验证码识别失败: {e}")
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
    
    def _check_captcha_error(self, text: str) -> bool:
        """检查是否验证码错误"""
        for pattern in self.CAPTCHA_ERROR_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _parse_success(self, text: str) -> SigninResult:
        """解析签到成功消息"""
        earned = None
        total = None
        
        # "签到成功，获得了 12积分" -> 获得 12 积分
        match = re.search(r"获得了?\s*(\d+)\s*积分", text)
        if match:
            earned = int(match.group(1))
        
        # "总积分：1869" -> 总共 1869 积分
        match = re.search(r"总积分[：:]\s*(\d+)", text)
        if match:
            total = int(match.group(1))
        
        self.logger.info(f"签到成功! 获得: {earned} 积分, 总计: {total} 积分")
        
        return self.success(
            message=text,
            points_earned=earned,
            total_points=total,
        )
    
    def _parse_already_signed(self, text: str) -> SigninResult:
        """解析已签到消息"""
        total = None
        
        # "当前积分:1899" -> 总共 1899 积分
        match = re.search(r"当前积分[：:]?\s*(\d+)", text)
        if match:
            total = int(match.group(1))
        
        # 也尝试匹配 "总积分：1899"
        if total is None:
            match = re.search(r"总积分[：:]\s*(\d+)", text)
            if match:
                total = int(match.group(1))
        
        self.logger.info(f"今日已签到，当前积分: {total}")
        
        return self.already_signed(
            message=text,
            total_points=total,
        )
