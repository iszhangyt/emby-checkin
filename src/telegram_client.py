"""
Telegram 客户端封装

提供 Pyrogram 客户端的封装，包含常用的消息操作方法。
"""
import asyncio
import logging
from typing import Optional, Callable, Any
from pathlib import Path

from pyrogram import Client
from pyrogram.types import Message
from pyrogram.errors import FloodWait, BadRequest


logger = logging.getLogger(__name__)


class TelegramClientWrapper:
    """
    Telegram 客户端封装类
    
    封装 Pyrogram Client，提供签到相关的常用操作。
    """
    
    def __init__(
        self,
        session_name: str,
        api_id: int,
        api_hash: str,
        phone: str,
        workdir: str = "./sessions",
    ):
        """
        初始化客户端
        
        Args:
            session_name: 会话文件名
            api_id: Telegram API ID
            api_hash: Telegram API Hash
            phone: 手机号
            workdir: 会话文件存储目录
        """
        self.session_name = session_name
        self.phone = phone
        
        # 确保会话目录存在
        Path(workdir).mkdir(parents=True, exist_ok=True)
        
        self.client = Client(
            name=session_name,
            api_id=api_id,
            api_hash=api_hash,
            phone_number=phone,
            workdir=workdir,
        )
        
        self._started = False
    
    async def start(self) -> None:
        """启动客户端"""
        if not self._started:
            logger.info(f"正在启动 Telegram 客户端: {self.session_name}")
            await self.client.start()
            self._started = True
            
            me = await self.client.get_me()
            logger.info(f"已登录: {me.first_name} (@{me.username or 'N/A'})")
    
    async def stop(self) -> None:
        """停止客户端"""
        if self._started:
            logger.info(f"正在停止 Telegram 客户端: {self.session_name}")
            await self.client.stop()
            self._started = False
    
    async def __aenter__(self):
        await self.start()
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.stop()
    
    async def send_message(
        self,
        chat: str | int,
        text: str,
    ) -> Message:
        """
        发送消息
        
        Args:
            chat: 目标聊天（用户名或 ID）
            text: 消息文本
            
        Returns:
            发送的消息对象
        """
        try:
            msg = await self.client.send_message(chat, text)
            logger.debug(f"发送消息到 {chat}: {text}")
            return msg
        except FloodWait as e:
            logger.warning(f"触发 FloodWait，等待 {e.value} 秒")
            await asyncio.sleep(e.value)
            return await self.send_message(chat, text)
    
    async def click_inline_button(
        self,
        chat: str | int,
        message_id: int,
        callback_data: str | bytes,
        timeout: int = 30,
        wait_response: bool = False,
    ) -> Optional[str]:
        """
        点击 inline button
        
        Args:
            chat: 聊天（用户名或 ID）
            message_id: 包含按钮的消息 ID
            callback_data: 按钮的 callback_data
            timeout: 超时时间（秒）
            wait_response: 是否等待机器人回调响应
            
        Returns:
            机器人的响应文本（如果有且等待响应）
        """
        try:
            if isinstance(callback_data, str):
                callback_data = callback_data.encode()
            
            # 获取 peer
            peer = await self.client.resolve_peer(chat)
            
            if wait_response:
                # 使用 request_callback_answer 等待响应
                result = await self.client.request_callback_answer(
                    chat_id=chat,
                    message_id=message_id,
                    callback_data=callback_data,
                    timeout=timeout,
                )
                logger.debug(f"点击按钮: {callback_data}, 响应: {result}")
                return result.message if result else None
            else:
                # 直接发送回调请求，不等待响应
                from pyrogram.raw.functions.messages import GetBotCallbackAnswer
                from pyrogram.raw.types import InputPeerUser, InputPeerChat
                
                try:
                    # 发送请求但设置很短的超时
                    await asyncio.wait_for(
                        self.client.invoke(
                            GetBotCallbackAnswer(
                                peer=peer,
                                msg_id=message_id,
                                data=callback_data,
                            )
                        ),
                        timeout=1.0  # 只等待1秒
                    )
                except asyncio.TimeoutError:
                    # 超时是正常的，机器人可能不回应
                    pass
                except BadRequest:
                    # BOT_RESPONSE_TIMEOUT 等错误也是正常的
                    pass
                
                logger.debug(f"点击按钮: {callback_data}")
                return None
            
        except BadRequest as e:
            logger.error(f"点击按钮失败: {e}")
            raise
    
    async def wait_for_message(
        self,
        chat: str | int,
        timeout: int = 30,
        filter_func: Optional[Callable[[Message], bool]] = None,
    ) -> Optional[Message]:
        """
        等待聊天中的新消息
        
        Args:
            chat: 目标聊天
            timeout: 超时时间（秒）
            filter_func: 消息过滤函数，返回 True 表示匹配
            
        Returns:
            匹配的消息，超时返回 None
        """
        from pyrogram.handlers import MessageHandler
        
        received_message: Optional[Message] = None
        event = asyncio.Event()
        
        # 获取聊天 ID
        if isinstance(chat, str):
            chat_entity = await self.client.get_chat(chat)
            chat_id = chat_entity.id
        else:
            chat_id = chat
        
        async def message_callback(client: Client, message: Message):
            nonlocal received_message
            
            # 检查是否来自目标聊天
            if message.chat.id != chat_id:
                return
            
            # 应用过滤器
            if filter_func and not filter_func(message):
                return
            
            received_message = message
            event.set()
        
        # 创建并添加 handler
        handler = MessageHandler(message_callback)
        self.client.add_handler(handler)
        
        try:
            # 等待消息或超时
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return received_message
        except asyncio.TimeoutError:
            logger.warning(f"等待消息超时 ({timeout}s)")
            return None
        finally:
            # 移除处理器
            self.client.remove_handler(handler)
    
    async def get_message(
        self,
        chat: str | int,
        message_id: int,
    ) -> Optional[Message]:
        """
        获取指定消息
        
        Args:
            chat: 聊天
            message_id: 消息 ID
            
        Returns:
            消息对象
        """
        try:
            messages = await self.client.get_messages(chat, message_id)
            return messages if isinstance(messages, Message) else None
        except Exception as e:
            logger.error(f"获取消息失败: {e}")
            return None
    
    async def wait_for_message_edit(
        self,
        chat: str | int,
        message_id: int,
        timeout: int = 30,
        check_interval: float = 1.0,
        original_text: Optional[str] = None,
    ) -> Optional[Message]:
        """
        等待消息被编辑
        
        通过轮询检查消息是否被修改（内容或按钮变化）。
        
        Args:
            chat: 聊天
            message_id: 消息 ID
            timeout: 超时时间（秒）
            check_interval: 检查间隔（秒）
            original_text: 原始文本，用于比对是否变化
            
        Returns:
            编辑后的消息，超时返回 None
        """
        start_time = asyncio.get_event_loop().time()
        
        # 获取原始消息状态
        original_msg = await self.get_message(chat, message_id)
        if not original_msg:
            return None
        
        if original_text is None:
            original_text = original_msg.text or ""
        
        # 原始按钮数量
        original_buttons = 0
        if original_msg.reply_markup:
            for row in original_msg.reply_markup.inline_keyboard:
                original_buttons += len(row)
        
        while True:
            elapsed = asyncio.get_event_loop().time() - start_time
            if elapsed >= timeout:
                logger.warning(f"等待消息编辑超时 ({timeout}s)")
                return None
            
            await asyncio.sleep(check_interval)
            
            current_msg = await self.get_message(chat, message_id)
            if not current_msg:
                continue
            
            current_text = current_msg.text or ""
            
            # 当前按钮数量
            current_buttons = 0
            if current_msg.reply_markup:
                for row in current_msg.reply_markup.inline_keyboard:
                    current_buttons += len(row)
            
            # 检查是否有变化
            if current_text != original_text or current_buttons != original_buttons:
                logger.debug(f"检测到消息变化: {original_text[:50]}... -> {current_text[:50]}...")
                return current_msg
    
    def get_raw_client(self) -> Client:
        """获取原始 Pyrogram Client（用于高级操作）"""
        return self.client
    
    async def mark_as_read(self, chat: str | int) -> bool:
        """
        将聊天中的消息标记为已读
        
        Args:
            chat: 目标聊天（用户名或 ID）
            
        Returns:
            是否成功标记为已读
        """
        try:
            await self.client.read_chat_history(chat)
            logger.debug(f"已将 {chat} 的消息标记为已读")
            return True
        except Exception as e:
            logger.warning(f"标记已读失败: {e}")
            return False
