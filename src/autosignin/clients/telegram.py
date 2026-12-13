"""
Telegram 客户端封装与高可靠 Bot 会话原语

设计要点：
1. 集中收敛全部 Pyrogram 底层调用，禁止上层服务直接穿透访问原始 Client；
2. 通过消息水位线（watermark_id）+ 临时事件监听（MessageHandler / EditedMessageHandler）
   + 受控轮询兜底，彻底消灭盲等 sleep 导致读到历史旧消息的问题；
3. 将按钮点击后的 4 种结果（回调弹窗、原消息编辑、原消息删除、新消息到达）
   封装为结构化的 ClickOutcome，便于所有流程模板精准判定。
"""
import asyncio
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import unquote

from pyrogram import Client
from pyrogram.errors import BadRequest, FloodWait
from pyrogram.handlers import EditedMessageHandler, MessageHandler
from pyrogram.raw import functions
from pyrogram.raw.functions.messages import GetBotCallbackAnswer
from pyrogram.types import Message

logger = logging.getLogger(__name__)


def get_message_text(message: Any) -> str:
    """安全提取消息正文或媒体说明文字"""
    if message is None:
        return ""
    return (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()


def get_inline_buttons(message: Any) -> list[Any]:
    """展平获取消息中的所有内联按钮"""
    if message is None:
        return []
    reply_markup = getattr(message, "reply_markup", None)
    if reply_markup is None:
        return []
    keyboard = getattr(reply_markup, "inline_keyboard", None)
    if not keyboard:
        return []
    buttons: list[Any] = []
    for row in keyboard:
        buttons.extend(row)
    return buttons


def find_inline_button(
    message: Any,
    button_text: str,
    *,
    partial_match: bool = True,
) -> Optional[Any]:
    """在消息内联键盘中按文案查找首个匹配的按钮"""
    for button in get_inline_buttons(message):
        text = getattr(button, "text", "") or ""
        if partial_match:
            if button_text in text:
                return button
        elif text == button_text:
            return button
    return None


def extract_message_media(message: Any) -> tuple[Optional[Any], bool]:
    """
    提取消息中的可下载媒体对象

    Returns:
        (media_obj, is_animation) 元组；无媒体返回 (None, False)
    """
    if message is None:
        return None, False

    animation = getattr(message, "animation", None)
    if animation is not None:
        return animation, True

    photo = getattr(message, "photo", None)
    if photo is not None:
        return photo, False

    document = getattr(message, "document", None)
    if document is not None:
        mime_type = (getattr(document, "mime_type", None) or "").lower()
        is_anim = mime_type in ("image/gif", "video/mp4")
        return document, is_anim

    return None, False


def _buttons_signature(message: Any) -> tuple[tuple[str, bytes | str | None], ...]:
    """生成消息按钮列表指纹，用于检测原消息是否发生了按钮变更"""
    return tuple(
        (getattr(btn, "text", ""), getattr(btn, "callback_data", None))
        for btn in get_inline_buttons(message)
    )


def _is_bot_message(message: Any) -> bool:
    """判断消息是否由机器人发出（排除自己发送的命令）"""
    if message is None or getattr(message, "empty", False):
        return False
    if getattr(message, "outgoing", False):
        return False
    from_user = getattr(message, "from_user", None)
    if from_user is not None:
        return bool(getattr(from_user, "is_bot", False))
    return True


@dataclass
class ClickOutcome:
    """点击内联按钮后的综合观测结果"""

    callback_answer: Optional[str] = None
    edited_message: Optional[Any] = None
    new_messages: list[Any] = field(default_factory=list)
    message_deleted: bool = False

    @property
    def latest_new_message(self) -> Optional[Any]:
        """获取最新到达的一条机器人新消息"""
        return self.new_messages[-1] if self.new_messages else None

    @property
    def has_any_signal(self) -> bool:
        """是否观测到任何明确反馈"""
        return bool(
            self.callback_answer
            or self.edited_message is not None
            or self.new_messages
            or self.message_deleted
        )


class TelegramClientWrapper:
    """Pyrogram 用户态客户端安全封装"""

    def __init__(
        self,
        session_name: str,
        api_id: int,
        api_hash: str,
        phone: str = "",
        workdir: str = "./sessions",
    ):
        self.session_name = session_name
        self.phone = phone

        Path(workdir).mkdir(parents=True, exist_ok=True)
        client_kwargs: dict[str, Any] = {
            "name": session_name,
            "api_id": api_id,
            "api_hash": api_hash,
            "workdir": workdir,
        }
        if phone:
            client_kwargs["phone_number"] = phone

        self._client = Client(**client_kwargs)
        self._started = False
        self._chat_id_cache: dict[str, int] = {}

    async def start(self) -> None:
        """启动客户端并校验登录态"""
        if not self._started:
            logger.info("正在启动 Telegram 客户端: %s", self.session_name)
            await self._client.start()
            self._started = True
            me = await self._client.get_me()
            logger.info("Telegram 已登录: %s (@%s)", me.first_name, me.username or "N/A")

    async def stop(self) -> None:
        """安全停止客户端并释放连接"""
        if self._started:
            logger.info("正在关闭 Telegram 客户端: %s", self.session_name)
            try:
                await self._client.stop()
            finally:
                self._started = False
                self._chat_id_cache.clear()

    async def __aenter__(self) -> "TelegramClientWrapper":
        await self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.stop()

    def open_bot_session(self, bot_username: str, default_timeout: int = 30) -> "BotSession":
        """创建面向指定机器人的水位线交互会话"""
        return BotSession(
            client=self,
            bot_username=bot_username,
            default_timeout=default_timeout,
        )

    async def resolve_chat_id(self, chat: str | int) -> int:
        """解析并缓存目标聊天的数字 ID"""
        if isinstance(chat, int):
            return chat
        key = chat.lstrip("@").lower()
        if key not in self._chat_id_cache:
            entity = await self._client.get_chat(chat)
            self._chat_id_cache[key] = entity.id
        return self._chat_id_cache[key]

    async def send_message(
        self,
        chat: str | int,
        text: str,
        *,
        max_flood_retries: int = 2,
        max_flood_wait: int = 60,
    ) -> Message:
        """发送文本消息，遇到合理范围内的 FloodWait 自动等待重试"""
        for attempt in range(max_flood_retries + 1):
            try:
                msg = await self._client.send_message(chat, text)
                logger.debug("已发送消息至 %s (msg_id=%s): %s", chat, msg.id, text)
                return msg
            except FloodWait as exc:
                wait_seconds = int(getattr(exc, "value", 5))
                if attempt >= max_flood_retries or wait_seconds > max_flood_wait:
                    logger.error("发送消息触发严重 FloodWait (%ds)，放弃重试", wait_seconds)
                    raise
                logger.warning("发送消息触发 FloodWait，等待 %d 秒 (%d/%d)", wait_seconds, attempt + 1, max_flood_retries)
                await asyncio.sleep(wait_seconds)
        raise RuntimeError("发送消息失败：超出 FloodWait 重试次数")

    async def get_latest_message_id(self, chat: str | int) -> int:
        """获取指定聊天当前最新一条消息的 ID（无历史消息时返回 0）"""
        try:
            async for msg in self._client.get_chat_history(chat, limit=1):
                return int(msg.id)
            return 0
        except Exception as exc:
            logger.debug("获取 %s 最新消息 ID 失败: %s", chat, exc)
            return 0

    async def get_bot_messages_after(
        self,
        chat: str | int,
        min_message_id: int,
        *,
        limit: int = 10,
    ) -> list[Message]:
        """
        仅获取消息 ID 严格大于 min_message_id 的机器人消息（按 ID 升序）

        确保绝不会误读到本次交互之前的历史旧消息。
        """
        matched: list[Message] = []
        try:
            async for msg in self._client.get_chat_history(chat, limit=limit):
                if msg.id <= min_message_id:
                    break
                if _is_bot_message(msg):
                    matched.append(msg)
        except Exception as exc:
            logger.debug("查询 %s 新消息失败: %s", chat, exc)
            return []

        matched.sort(key=lambda m: m.id)
        return matched

    async def get_message(self, chat: str | int, message_id: int) -> Optional[Message]:
        """获取单条消息；若消息已被删除（empty=True）统一返回 None"""
        try:
            msg = await self._client.get_messages(chat, message_id)
            if isinstance(msg, list):
                msg = msg[0] if msg else None
            if msg is None or getattr(msg, "empty", False):
                return None
            return msg
        except Exception as exc:
            logger.debug("获取消息 %s#%s 失败: %s", chat, message_id, exc)
            return None

    async def click_inline_button(
        self,
        chat: str | int,
        message_id: int,
        callback_data: str | bytes,
        *,
        timeout: int = 10,
        wait_response: bool = True,
        _flood_retry: int = 0,
    ) -> Optional[str]:
        """
        点击内联按钮

        Returns:
            机器人回调弹窗消息（如果有）；机器人无弹窗回复或原消息被删除时返回 None
        """
        raw_data = callback_data.encode("utf-8") if isinstance(callback_data, str) else callback_data
        try:
            if wait_response:
                result = await self._client.request_callback_answer(
                    chat_id=chat,
                    message_id=message_id,
                    callback_data=raw_data,
                    timeout=timeout,
                )
                answer_text = (getattr(result, "message", None) or "").strip() if result else ""
                logger.debug("点击按钮回调完成: msg_id=%s, answer=%r", message_id, answer_text)
                return answer_text or None

            peer = await self._client.resolve_peer(chat)
            try:
                await asyncio.wait_for(
                    self._client.invoke(
                        GetBotCallbackAnswer(peer=peer, msg_id=message_id, data=raw_data)
                    ),
                    timeout=min(2.0, float(timeout)),
                )
            except (asyncio.TimeoutError, TimeoutError, BadRequest):
                pass
            return None
        except FloodWait as exc:
            wait_seconds = int(getattr(exc, "value", 5))
            if _flood_retry >= 2 or wait_seconds > 60:
                logger.error("点击按钮触发严重 FloodWait (%ds)，放弃重试", wait_seconds)
                raise
            logger.warning("点击按钮触发 FloodWait，等待 %d 秒 (%d/2)", wait_seconds, _flood_retry + 1)
            await asyncio.sleep(wait_seconds)
            return await self.click_inline_button(
                chat,
                message_id,
                raw_data,
                timeout=timeout,
                wait_response=wait_response,
                _flood_retry=_flood_retry + 1,
            )
        except (asyncio.TimeoutError, TimeoutError):
            logger.debug("按钮回调响应超时（可能机器人直接发送/编辑消息而非弹窗）: msg_id=%s", message_id)
            return None
        except BadRequest as exc:
            # 常见情况：BOT_RESPONSE_TIMEOUT、MESSAGE_ID_INVALID（机器人立刻删除了面板消息）
            logger.debug("点击按钮返回 BadRequest（msg_id=%s）: %s", message_id, exc)
            return None

    async def download_media_bytes(self, media: Any) -> Optional[bytes]:
        """下载媒体对象为内存字节流"""
        try:
            data = await self._client.download_media(media, in_memory=True)
            if data is None:
                return None
            if hasattr(data, "getbuffer"):
                return bytes(data.getbuffer())
            if isinstance(data, (bytes, bytearray)):
                return bytes(data)
            return None
        except Exception as exc:
            logger.error("下载媒体失败: %s", exc)
            return None

    async def request_web_app_init_data(
        self,
        bot_username: str,
        web_app_url: str,
        *,
        platform: str = "tdesktop",
        from_bot_menu: bool = True,
    ) -> Optional[str]:
        """通过 Pyrogram RequestWebView 获取 Telegram Mini App 的 tgWebAppData"""
        try:
            bot_peer = await self._client.resolve_peer(bot_username)
            result = await self._client.invoke(
                functions.messages.RequestWebView(
                    peer=bot_peer,
                    bot=bot_peer,
                    platform=platform,
                    url=web_app_url,
                    from_bot_menu=from_bot_menu,
                )
            )
            url = getattr(result, "url", "") if result else ""
            if not url or "#" not in url:
                logger.error("RequestWebView 未返回包含 fragment 的有效 URL")
                return None

            fragment = url.split("#", 1)[1]
            for part in fragment.split("&"):
                if "=" not in part:
                    continue
                key, value = part.split("=", 1)
                if key == "tgWebAppData":
                    init_data = unquote(value)
                    if init_data:
                        return init_data

            logger.error("无法从 WebView URL 中解析 tgWebAppData")
            return None
        except Exception as exc:
            logger.error("获取 Mini App initData 失败: %s", exc)
            return None

    async def mark_as_read(self, chat: str | int) -> bool:
        """将目标聊天标记为已读"""
        try:
            await self._client.read_chat_history(chat)
            logger.debug("已将 %s 对话标记为已读", chat)
            return True
        except Exception as exc:
            logger.debug("标记已读失败（不影响签到结果）: %s", exc)
            return False

    def add_message_handler(self, callback: Callable[..., Any]) -> MessageHandler:
        """挂载临时新消息监听器"""
        handler = MessageHandler(callback)
        self._client.add_handler(handler)
        return handler

    def add_edited_message_handler(self, callback: Callable[..., Any]) -> EditedMessageHandler:
        """挂载临时消息编辑监听器"""
        handler = EditedMessageHandler(callback)
        self._client.add_handler(handler)
        return handler

    def remove_handler(self, handler: Any) -> None:
        """安全移除临时监听器"""
        try:
            self._client.remove_handler(handler)
        except Exception as exc:
            logger.debug("移除消息监听器时忽略异常: %s", exc)


class BotSession:
    """
    面向单个机器人的高可靠交互会话

    通过维护单调递增的 watermark_id + 事件监听 + 受控轮询，
    确保所有收发、点击与菜单导航操作都不受旧历史消息干扰。
    """

    def __init__(
        self,
        client: TelegramClientWrapper,
        bot_username: str,
        default_timeout: int = 30,
    ):
        self.client = client
        self.bot_username = bot_username
        self.default_timeout = default_timeout
        self.watermark_id: int = 0
        self._chat_id: Optional[int] = None

    async def _ensure_chat_id(self) -> int:
        if self._chat_id is None:
            self._chat_id = await self.client.resolve_chat_id(self.bot_username)
        return self._chat_id

    def advance_watermark(self, message_id: int) -> None:
        """单调推进当前会话的消息水位线"""
        if message_id > self.watermark_id:
            self.watermark_id = message_id

    async def capture_watermark(self) -> int:
        """在签到流程开始前捕获当前最新消息 ID 作为水位线"""
        latest_id = await self.client.get_latest_message_id(self.bot_username)
        self.advance_watermark(latest_id)
        logger.debug("会话 @%s 初始化水位线: %d", self.bot_username, self.watermark_id)
        return self.watermark_id

    async def send_and_wait_reply(
        self,
        text: str,
        *,
        timeout: Optional[int] = None,
        predicate: Optional[Callable[[Any], bool]] = None,
        poll_interval: float = 0.5,
    ) -> Optional[Any]:
        """
        发送消息并等待机器人回复（严格过滤 id > sent.id 的新消息）

        先挂载事件监听器再发送消息，避免回包极快时丢失事件；
        同时配合受控轮询兜底，兼顾低延迟与抗断连能力。
        """
        effective_timeout = timeout or self.default_timeout
        chat_id = await self._ensure_chat_id()
        baseline_id = self.watermark_id
        received_candidates: list[Any] = []
        event = asyncio.Event()

        async def _on_message(_client: Any, msg: Any) -> None:
            if getattr(getattr(msg, "chat", None), "id", None) != chat_id:
                return
            if not _is_bot_message(msg):
                return
            if int(msg.id) <= baseline_id:
                return
            received_candidates.append(msg)
            event.set()

        def _pick_matched() -> Optional[Any]:
            for msg in received_candidates:
                if int(msg.id) <= baseline_id:
                    continue
                if predicate is None or predicate(msg):
                    return msg
            return None

        handler = self.client.add_message_handler(_on_message)
        try:
            sent_msg = await self.client.send_message(self.bot_username, text)
            # 以已发出消息 ID 作为精确下界，避免捕获发送前瞬间到达的无关广播
            baseline_id = max(baseline_id, int(sent_msg.id))
            self.advance_watermark(baseline_id)

            deadline = time.monotonic() + effective_timeout
            while time.monotonic() < deadline:
                event.clear()
                matched = _pick_matched()
                if matched is not None:
                    self.advance_watermark(int(matched.id))
                    return matched

                # 受控轮询兜底（严格按 min_message_id 过滤）
                recent = await self.client.get_bot_messages_after(
                    self.bot_username, baseline_id, limit=10
                )
                for msg in recent:
                    if predicate is None or predicate(msg):
                        self.advance_watermark(int(msg.id))
                        return msg

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    await asyncio.wait_for(event.wait(), timeout=min(poll_interval, remaining))
                except (asyncio.TimeoutError, TimeoutError):
                    continue

            matched = _pick_matched()
            if matched is not None:
                self.advance_watermark(int(matched.id))
                return matched

            logger.warning("等待 @%s 回复超时 (%ds)", self.bot_username, effective_timeout)
            return None
        finally:
            self.client.remove_handler(handler)

    async def click_and_wait_outcome(
        self,
        message: Any,
        button: Any,
        *,
        wait_callback: bool = True,
        wait_reply: bool = True,
        callback_is_terminal: Optional[Callable[[str], bool]] = None,
        timeout: Optional[int] = None,
        poll_interval: float = 0.5,
        settle_delay: float = 0.8,
    ) -> ClickOutcome:
        """
        点击指定消息的内联按钮并原子化收集全部可能的反馈

        捕获：
        - 回调弹窗文本（callback_answer）；
        - 原消息被编辑后的新内容/新按钮（edited_message）；
        - 点击后到达的新机器人消息（new_messages，严格 id > before_id）；
        - 原消息是否被机器人删除（message_deleted）。
        """
        effective_timeout = timeout or self.default_timeout
        chat_id = await self._ensure_chat_id()
        target_msg_id = int(message.id)
        before_id = max(self.watermark_id, target_msg_id)
        before_text = get_message_text(message)
        before_buttons = _buttons_signature(message)

        outcome = ClickOutcome()
        signal_event = asyncio.Event()
        seen_new_ids: set[int] = set()

        async def _on_new_message(_client: Any, msg: Any) -> None:
            if getattr(getattr(msg, "chat", None), "id", None) != chat_id:
                return
            if not _is_bot_message(msg):
                return
            if msg.id <= before_id or msg.id in seen_new_ids:
                return
            seen_new_ids.add(int(msg.id))
            outcome.new_messages.append(msg)
            self.advance_watermark(int(msg.id))
            signal_event.set()

        async def _on_edited_message(_client: Any, msg: Any) -> None:
            if getattr(getattr(msg, "chat", None), "id", None) != chat_id:
                return
            if int(msg.id) != target_msg_id:
                return
            if get_message_text(msg) != before_text or _buttons_signature(msg) != before_buttons:
                outcome.edited_message = msg
                signal_event.set()

        msg_handler = self.client.add_message_handler(_on_new_message)
        edit_handler = self.client.add_edited_message_handler(_on_edited_message)

        try:
            callback_data = getattr(button, "callback_data", None)
            if callback_data is None:
                logger.warning("按钮 '%s' 缺少 callback_data，无法点击", getattr(button, "text", ""))
                return outcome

            callback_timeout = min(effective_timeout, 10)
            answer = await self.client.click_inline_button(
                self.bot_username,
                target_msg_id,
                callback_data,
                timeout=callback_timeout,
                wait_response=wait_callback,
            )
            if answer:
                outcome.callback_answer = answer
                # 仅当未指定终态判别函数，或判别函数确认弹窗已给出终态结论时才提前返回；
                # 若弹窗仅为通用/过渡提示（如 "✔️ Done!"、"🌐查询中..."），继续收集新消息与编辑结果。
                if callback_is_terminal is None or callback_is_terminal(answer):
                    return outcome

            if not wait_reply:
                return outcome

            deadline = time.monotonic() + effective_timeout
            deleted_observed_at: Optional[float] = None

            while time.monotonic() < deadline:
                # 1. 受控轮询新消息
                recent = await self.client.get_bot_messages_after(
                    self.bot_username, before_id, limit=10
                )
                for msg in recent:
                    if int(msg.id) not in seen_new_ids:
                        seen_new_ids.add(int(msg.id))
                        outcome.new_messages.append(msg)
                        self.advance_watermark(int(msg.id))

                # 2. 检查原消息是否被编辑或删除
                current_msg = await self.client.get_message(self.bot_username, target_msg_id)
                if current_msg is None:
                    outcome.message_deleted = True
                    if deleted_observed_at is None:
                        deleted_observed_at = time.monotonic()
                elif (
                    get_message_text(current_msg) != before_text
                    or _buttons_signature(current_msg) != before_buttons
                ):
                    outcome.edited_message = current_msg

                # 3. 收到新消息或编辑结果时，稍等极短片刻让并随消息（如先图后改面板）落地后返回
                if outcome.new_messages or outcome.edited_message is not None:
                    if settle_delay > 0:
                        await asyncio.sleep(min(settle_delay, max(0.0, deadline - time.monotonic())))
                        extra = await self.client.get_bot_messages_after(
                            self.bot_username, before_id, limit=10
                        )
                        for msg in extra:
                            if int(msg.id) not in seen_new_ids:
                                seen_new_ids.add(int(msg.id))
                                outcome.new_messages.append(msg)
                                self.advance_watermark(int(msg.id))
                        # 同步补查原消息是否刚刚完成编辑或删除（应对先发图再改面板的场景）
                        settled_msg = await self.client.get_message(self.bot_username, target_msg_id)
                        if settled_msg is None:
                            outcome.message_deleted = True
                        elif (
                            get_message_text(settled_msg) != before_text
                            or _buttons_signature(settled_msg) != before_buttons
                        ):
                            outcome.edited_message = settled_msg
                    break

                # 若原消息已删除，给机器人最多 3 秒发出配套的结果新消息，随后退出避免死等完整超时
                if deleted_observed_at is not None and (time.monotonic() - deleted_observed_at) >= 3.0:
                    break

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    await asyncio.wait_for(signal_event.wait(), timeout=min(poll_interval, remaining))
                except (asyncio.TimeoutError, TimeoutError):
                    continue

            outcome.new_messages.sort(key=lambda m: int(m.id))
            return outcome
        finally:
            self.client.remove_handler(msg_handler)
            self.client.remove_handler(edit_handler)

    async def navigate_menu(
        self,
        panel_message: Any,
        menu_path: list[str] | tuple[str, ...],
        *,
        timeout: Optional[int] = None,
    ) -> Optional[Any]:
        """沿多级菜单路径依次点击按钮，返回最终停驻的面板消息"""
        current = panel_message
        for step_text in menu_path:
            button = find_inline_button(current, step_text, partial_match=True)
            if button is None:
                logger.warning("菜单导航失败：未找到按钮 '%s'", step_text)
                return None
            logger.info("点击菜单按钮: %s", getattr(button, "text", step_text))
            outcome = await self.click_and_wait_outcome(
                current,
                button,
                wait_callback=False,
                wait_reply=True,
                timeout=timeout,
            )
            if outcome.edited_message is not None:
                current = outcome.edited_message
            elif outcome.latest_new_message is not None:
                current = outcome.latest_new_message
            else:
                logger.warning("点击菜单按钮 '%s' 后未检测到面板更新", step_text)
                return None
        return current

    async def download_media_bytes(self, media: Any) -> Optional[bytes]:
        """下载媒体字节流"""
        return await self.client.download_media_bytes(media)

    async def request_web_app_init_data(
        self,
        web_app_url: str,
        *,
        platform: str = "tdesktop",
        from_bot_menu: bool = True,
    ) -> Optional[str]:
        """获取当前机器人的 Mini App initData"""
        return await self.client.request_web_app_init_data(
            self.bot_username,
            web_app_url,
            platform=platform,
            from_bot_menu=from_bot_menu,
        )

    async def mark_as_read(self) -> bool:
        """将当前机器人聊天标为已读"""
        return await self.client.mark_as_read(self.bot_username)
