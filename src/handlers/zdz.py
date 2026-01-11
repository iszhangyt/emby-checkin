"""
终点站 Emby 签到处理器

签到流程：
1. 发送 /checkin 命令
2. 机器人返回带图片的验证消息，图片显示一个品牌/物品
3. 下方有多个按钮选项
4. 使用 AI 识别图片后点击正确按钮
5. 签到成功或失败
"""
import asyncio
import logging
import re
from typing import Optional

from pyrogram.types import Message

from ..base_handler import BaseSigninHandler
from ..registry import register_handler
from ..result import SigninResult, SigninStatus
from ..image_recognizer import ImageRecognizer


logger = logging.getLogger(__name__)


@register_handler("zdz")
class ZdzHandler(BaseSigninHandler):
    """
    终点站 Emby 签到处理器
    
    机器人: @EmbyPublicBot
    命令: /checkin
    验证方式: 图片验证码 + 按钮选择
    """
    
    SIGNIN_COMMAND = "/checkin"
    
    # 已知的关键词模式
    SUCCESS_PATTERNS = [
        r"签到成功",
        r"获得了?\s*(\d+)\s*积分",
    ]
    
    ALREADY_SIGNED_PATTERNS = [
        r"已经签到",
        r"今[日天]已签",
        r"签到机会已用完",  # "你今天已签到或签到机会已用完"
    ]
    
    FAILED_PATTERNS = [
        r"签到失败",
        r"验证失败",
        r"回答错误",        # "回答错误，今日不能再签到了，请明天再试"
        r"今日不能再签到",
    ]
    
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
        
        try:
            # 1. 发送签到命令
            self.logger.info(f"发送签到命令: {self.SIGNIN_COMMAND}")
            await self.send_command(self.SIGNIN_COMMAND)
            
            # 2. 等待机器人响应（带图片的验证消息）
            await asyncio.sleep(2)  # 给机器人一点响应时间
            
            # 获取最新消息
            response = await self._get_bot_response()
            
            if not response:
                return self.timeout_result()
            
            # 检查是否已签到
            if self._check_already_signed(response):
                return self._parse_already_signed(response)
            
            # 检查是否是验证消息（应该有图片和按钮）
            if not response.photo:
                # 可能直接返回结果
                if self._check_success(response):
                    return self._parse_success(response)
                elif self._check_failed(response):
                    return self.failed(message=response.text or response.caption or "签到失败")
                else:
                    return self.error(f"未知响应: {response.text or response.caption}")
            
            # 3. 获取按钮选项
            buttons = self.get_all_buttons(response)
            if not buttons:
                return self.error("验证消息没有按钮选项")
            
            button_texts = [btn.text for btn in buttons]
            self.logger.info(f"验证按钮选项: {button_texts}")
            
            # 4. 下载图片并识别
            self.logger.info("正在下载验证码图片...")
            photo = response.photo
            photo_data = await self.client.client.download_media(photo, in_memory=True)
            
            if not photo_data:
                return self.error("无法下载验证码图片")
            
            # 获取图片字节数据
            photo_bytes = bytes(photo_data.getbuffer())
            
            self.logger.info("正在识别验证码...")
            correct_option = await recognizer.recognize_captcha(photo_bytes, button_texts)
            
            if not correct_option:
                return self.error("验证码识别失败")
            
            self.logger.info(f"识别结果: {correct_option}")
            
            # 5. 点击对应按钮
            # 找到匹配的按钮
            target_button = None
            for btn in buttons:
                if btn.text == correct_option or correct_option in btn.text or btn.text in correct_option:
                    target_button = btn
                    break
            
            if not target_button:
                return self.error(f"未找到匹配的按钮: {correct_option}")
            
            self.logger.info(f"点击按钮: {target_button.text}")
            
            # 点击按钮
            await self.client.click_inline_button(
                self.bot_username,
                response.id,
                target_button.callback_data,
                timeout=self.timeout,
            )
            
            # 6. 等待签到结果
            await asyncio.sleep(2)
            
            # 获取结果消息（可能是新消息或编辑后的消息）
            result_msg = await self._get_bot_response()
            
            if not result_msg:
                # 尝试重新获取原消息（可能被编辑）
                result_msg = await self.client.get_message(self.bot_username, response.id)
            
            if not result_msg:
                return self.timeout_result()
            
            # 7. 解析结果
            text = result_msg.text or result_msg.caption or ""
            
            if self._check_success(result_msg):
                return self._parse_success(result_msg)
            elif self._check_failed(result_msg):
                return self.failed(message=text, error="验证失败")
            else:
                # 不确定状态，返回原始文本
                return self.create_result(
                    SigninStatus.SUCCESS,
                    message=text,
                )
                
        except Exception as e:
            self.logger.exception("签到过程发生异常")
            return self.error(str(e))
    
    async def _get_bot_response(self) -> Optional[Message]:
        """获取机器人的最新响应"""
        try:
            # 获取与机器人的最近消息
            messages = []
            async for msg in self.client.client.get_chat_history(
                self.bot_username, limit=5
            ):
                messages.append(msg)
            
            # 找到机器人发送的最新消息（不是我们发的）
            for msg in messages:
                if msg.from_user and msg.from_user.is_bot:
                    return msg
            
            return None
        except Exception as e:
            self.logger.error(f"获取机器人响应失败: {e}")
            return None
    
    def _check_success(self, message: Message) -> bool:
        """检查是否签到成功"""
        text = message.text or message.caption or ""
        for pattern in self.SUCCESS_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _check_already_signed(self, message: Message) -> bool:
        """检查是否已签到"""
        text = message.text or message.caption or ""
        for pattern in self.ALREADY_SIGNED_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _check_failed(self, message: Message) -> bool:
        """检查是否签到失败"""
        text = message.text or message.caption or ""
        for pattern in self.FAILED_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _parse_success(self, message: Message) -> SigninResult:
        """解析成功消息"""
        text = message.text or message.caption or ""
        earned, total = self.extract_points(text)
        
        # 尝试从 "总分: XXX" 提取
        if total is None:
            match = re.search(r"总分[：:]\s*(\d+)", text)
            if match:
                total = int(match.group(1))
        
        self.logger.info(f"签到成功! 获得: {earned} 积分, 总计: {total} 积分")
        
        return self.success(
            message=text,
            points_earned=earned,
            total_points=total,
        )
    
    def _parse_already_signed(self, message: Message) -> SigninResult:
        """解析已签到消息"""
        text = message.text or message.caption or ""
        _, total = self.extract_points(text)
        
        return self.already_signed(
            message=text,
            total_points=total,
        )
