"""
签到处理器基类

定义签到处理器的抽象接口和通用工具方法。
"""
import asyncio
import logging
import re
from abc import ABC, abstractmethod
from typing import Optional, TYPE_CHECKING

from pyrogram.types import Message, InlineKeyboardButton

from .result import SigninResult, SigninStatus

if TYPE_CHECKING:
    from .telegram_client import TelegramClientWrapper
    from .config import EmbyServerConfig


logger = logging.getLogger(__name__)


class BaseSigninHandler(ABC):
    """
    签到处理器基类
    
    每种 Emby 服的签到需继承此类并实现 signin() 方法。
    提供常用的工具方法供子类使用。
    """
    
    def __init__(
        self,
        client: "TelegramClientWrapper",
        server_config: "EmbyServerConfig",
        account_name: str,
        timeout: int = 30,
    ):
        """
        初始化处理器
        
        Args:
            client: Telegram 客户端封装
            server_config: Emby 服配置
            account_name: 账号名称（用于日志）
            timeout: 默认超时时间（秒）
        """
        self.client = client
        self.server_config = server_config
        self.account_name = account_name
        self.timeout = timeout
        
        self.logger = logging.getLogger(
            f"{__name__}.{self.__class__.__name__}"
        )
    
    @property
    def bot_username(self) -> str:
        """机器人用户名"""
        return self.server_config.bot_username
    
    @property
    def emby_name(self) -> str:
        """Emby 服名称"""
        return self.server_config.name
    
    @abstractmethod
    async def signin(self) -> SigninResult:
        """
        执行签到流程
        
        子类必须实现此方法，完成签到并返回结果。
        
        Returns:
            SigninResult: 签到结果
        """
        pass
    
    async def run_signin(self) -> SigninResult:
        """
        执行签到流程（包装方法）
        
        执行签到并在完成后将机器人消息标记为已读。
        
        Returns:
            SigninResult: 签到结果
        """
        # 执行签到
        result = await self.signin()
        
        # 签到完成后，将机器人消息标记为已读
        try:
            await self.client.mark_as_read(self.bot_username)
        except Exception as e:
            self.logger.debug(f"标记已读时出错（不影响签到结果）: {e}")
        
        return result
    
    # ========== 工具方法 ==========
    
    async def send_command(self, command: str) -> Message:
        """
        向机器人发送命令
        
        Args:
            command: 命令文本（如 /start, /sign 等）
            
        Returns:
            发送的消息
        """
        self.logger.debug(f"发送命令: {command} -> @{self.bot_username}")
        return await self.client.send_message(self.bot_username, command)
    
    async def click_button_by_text(
        self,
        message: Message,
        button_text: str,
        partial_match: bool = True,
    ) -> Optional[str]:
        """
        根据按钮文字点击按钮
        
        Args:
            message: 包含按钮的消息
            button_text: 按钮文字
            partial_match: 是否部分匹配
            
        Returns:
            点击后机器人的响应（如果有）
        """
        button = self.find_button_by_text(message, button_text, partial_match)
        
        if not button:
            self.logger.warning(f"未找到按钮: {button_text}")
            return None
        
        if not button.callback_data:
            self.logger.warning(f"按钮 '{button.text}' 没有 callback_data")
            return None
        
        self.logger.debug(f"点击按钮: {button.text}")
        return await self.client.click_inline_button(
            self.bot_username,
            message.id,
            button.callback_data,
            timeout=self.timeout,
        )
    
    def find_button_by_text(
        self,
        message: Message,
        button_text: str,
        partial_match: bool = True,
    ) -> Optional[InlineKeyboardButton]:
        """
        在消息中查找按钮
        
        Args:
            message: 消息
            button_text: 按钮文字
            partial_match: 是否部分匹配
            
        Returns:
            找到的按钮，未找到返回 None
        """
        if not message.reply_markup:
            return None
        
        for row in message.reply_markup.inline_keyboard:
            for button in row:
                if partial_match:
                    if button_text in button.text:
                        return button
                else:
                    if button.text == button_text:
                        return button
        
        return None
    
    def get_all_buttons(self, message: Message) -> list[InlineKeyboardButton]:
        """
        获取消息中的所有按钮
        
        Args:
            message: 消息
            
        Returns:
            按钮列表
        """
        buttons = []
        if message.reply_markup:
            for row in message.reply_markup.inline_keyboard:
                buttons.extend(row)
        return buttons
    
    async def wait_for_bot_response(
        self,
        timeout: Optional[int] = None,
    ) -> Optional[Message]:
        """
        等待机器人的新消息
        
        Args:
            timeout: 超时时间（秒），默认使用 self.timeout
            
        Returns:
            机器人的消息，超时返回 None
        """
        return await self.client.wait_for_message(
            self.bot_username,
            timeout=timeout or self.timeout,
        )
    
    async def wait_for_message_update(
        self,
        message: Message,
        timeout: Optional[int] = None,
    ) -> Optional[Message]:
        """
        等待消息被编辑
        
        Args:
            message: 要监控的消息
            timeout: 超时时间（秒）
            
        Returns:
            编辑后的消息，超时返回 None
        """
        return await self.client.wait_for_message_edit(
            self.bot_username,
            message.id,
            timeout=timeout or self.timeout,
            original_text=message.text,
        )
    
    def extract_points(self, text: str) -> tuple[Optional[int], Optional[int]]:
        """
        从文本中提取积分信息
        
        尝试多种常见格式：
        - "获得 10 积分"
        - "+10 积分"
        - "当前积分: 100"
        - "积分余额: 100"
        
        Args:
            text: 文本
            
        Returns:
            (获得积分, 当前总积分) 元组，未找到则为 None
        """
        earned = None
        total = None
        
        # 获得积分的模式
        earned_patterns = [
            r"[+＋]\s*(\d+)\s*(?:积分|分)",
            r"获得[了]?\s*(\d+)\s*(?:积分|分)",
            r"签到成功.*?(\d+)\s*(?:积分|分)",
        ]
        
        for pattern in earned_patterns:
            match = re.search(pattern, text)
            if match:
                earned = int(match.group(1))
                break
        
        # 总积分的模式
        total_patterns = [
            r"(?:当前|现有|累计|总)?积分[：:]\s*(\d+)",
            r"(?:积分)?余额[：:]\s*(\d+)",
            r"(?:你|您)的积分[：:]\s*(\d+)",
        ]
        
        for pattern in total_patterns:
            match = re.search(pattern, text)
            if match:
                total = int(match.group(1))
                break
        
        return earned, total
    
    def create_result(
        self,
        status: SigninStatus,
        message: str = "",
        points_earned: Optional[int] = None,
        total_points: Optional[int] = None,
        error: Optional[str] = None,
    ) -> SigninResult:
        """
        创建签到结果
        
        Args:
            status: 签到状态
            message: 结果消息
            points_earned: 获得积分
            total_points: 当前总积分
            error: 错误信息
            
        Returns:
            SigninResult 对象
        """
        return SigninResult(
            status=status,
            emby_name=self.emby_name,
            account_name=self.account_name,
            message=message,
            points_earned=points_earned,
            total_points=total_points,
            error=error,
        )
    
    def success(
        self,
        message: str = "",
        points_earned: Optional[int] = None,
        total_points: Optional[int] = None,
    ) -> SigninResult:
        """创建成功结果的快捷方法"""
        return self.create_result(
            SigninStatus.SUCCESS,
            message=message,
            points_earned=points_earned,
            total_points=total_points,
        )
    
    def already_signed(
        self,
        message: str = "",
        total_points: Optional[int] = None,
    ) -> SigninResult:
        """创建已签到结果的快捷方法"""
        return self.create_result(
            SigninStatus.ALREADY_SIGNED,
            message=message,
            total_points=total_points,
        )
    
    def failed(self, message: str = "", error: Optional[str] = None) -> SigninResult:
        """创建失败结果的快捷方法"""
        return self.create_result(
            SigninStatus.FAILED,
            message=message,
            error=error,
        )
    
    def error(self, error: str) -> SigninResult:
        """创建错误结果的快捷方法"""
        return self.create_result(
            SigninStatus.ERROR,
            error=error,
        )
    
    def timeout_result(self) -> SigninResult:
        """创建超时结果的快捷方法"""
        return self.create_result(
            SigninStatus.TIMEOUT,
            error=f"签到超时 ({self.timeout}s)",
        )
