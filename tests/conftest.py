"""pytest 公共夹具与 Mock 基础设施。"""
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

from autosignin.clients.telegram import BotSession
from autosignin.providers.vision import VisionRecognizer


@dataclass
class FakeChat:
    id: int


@dataclass
class FakeUser:
    is_bot: bool = True


@dataclass
class FakeWebApp:
    url: str


@dataclass
class FakeButton:
    text: str
    callback_data: Optional[bytes | str] = b"cb"
    url: Optional[str] = None
    web_app: Optional[FakeWebApp] = None


@dataclass
class FakeMarkup:
    inline_keyboard: list[list[FakeButton]]


@dataclass
class FakeMedia:
    payload: bytes
    mime_type: str = "image/jpeg"


@dataclass
class FakeMessage:
    id: int
    chat: FakeChat = field(default_factory=lambda: FakeChat(1001))
    text: Optional[str] = None
    caption: Optional[str] = None
    from_user: FakeUser = field(default_factory=lambda: FakeUser(is_bot=True))
    outgoing: bool = False
    empty: bool = False
    reply_markup: Optional[FakeMarkup] = None
    photo: Optional[FakeMedia] = None
    animation: Optional[FakeMedia] = None
    document: Optional[FakeMedia] = None


class FakeTelegramClient:
    """
    模拟 TelegramClientWrapper，精确验证水位线、事件驱动、回调弹窗、
    消息编辑/删除、媒体下载、Mini App 认证与标已读行为。
    """

    def __init__(
        self,
        *,
        chat_id: int = 1001,
        initial_history: Optional[list[FakeMessage]] = None,
        on_send: Optional[Callable[["FakeTelegramClient", str, int], None]] = None,
        on_click: Optional[Callable[["FakeTelegramClient", int, bytes], Optional[str]]] = None,
        web_app_init_data: Optional[str] = None,
        fail_on_start: Optional[Exception] = None,
    ):
        self.chat_id = chat_id
        self.messages: list[FakeMessage] = list(initial_history or [])
        self.deleted_ids: set[int] = set()
        self._next_id = max((m.id for m in self.messages), default=0) + 1
        self._on_send = on_send
        self._on_click = on_click
        self.web_app_init_data = web_app_init_data
        self.fail_on_start = fail_on_start

        self.started = False
        self.stopped = False
        self.sent_texts: list[str] = []
        self.clicked_callbacks: list[tuple[int, bytes]] = []
        self.marked_read_chats: list[str | int] = []
        self.web_app_requests: list[tuple[str, bool]] = []
        self._msg_handlers: list[Callable[..., Any]] = []
        self._edit_handlers: list[Callable[..., Any]] = []

    async def __aenter__(self) -> "FakeTelegramClient":
        if self.fail_on_start is not None:
            raise self.fail_on_start
        self.started = True
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.stopped = True

    def open_bot_session(self, bot_username: str, default_timeout: int = 5) -> BotSession:
        return BotSession(client=self, bot_username=bot_username, default_timeout=default_timeout)  # type: ignore[arg-type]

    async def resolve_chat_id(self, chat: str | int) -> int:
        return self.chat_id

    def push_bot_message(
        self,
        *,
        text: Optional[str] = None,
        caption: Optional[str] = None,
        buttons: Optional[list[list[FakeButton]]] = None,
        photo: Optional[FakeMedia] = None,
        animation: Optional[FakeMedia] = None,
        document: Optional[FakeMedia] = None,
    ) -> FakeMessage:
        msg = FakeMessage(
            id=self._next_id,
            chat=FakeChat(self.chat_id),
            text=text,
            caption=caption,
            from_user=FakeUser(is_bot=True),
            reply_markup=FakeMarkup(buttons) if buttons else None,
            photo=photo,
            animation=animation,
            document=document,
        )
        self._next_id += 1
        self.messages.append(msg)
        return msg

    def edit_bot_message(
        self,
        message_id: int,
        *,
        text: Optional[str] = None,
        buttons: Optional[list[list[FakeButton]]] = None,
    ) -> Optional[FakeMessage]:
        for idx, msg in enumerate(self.messages):
            if msg.id == message_id:
                updated = FakeMessage(
                    id=msg.id,
                    chat=msg.chat,
                    text=text if text is not None else msg.text,
                    caption=msg.caption,
                    from_user=msg.from_user,
                    reply_markup=FakeMarkup(buttons) if buttons is not None else msg.reply_markup,
                    photo=msg.photo,
                )
                self.messages[idx] = updated
                return updated
        return None

    def delete_message(self, message_id: int) -> None:
        self.deleted_ids.add(message_id)

    async def send_message(self, chat: str | int, text: str) -> FakeMessage:
        self.sent_texts.append(text)
        sent = FakeMessage(
            id=self._next_id,
            chat=FakeChat(self.chat_id),
            text=text,
            from_user=FakeUser(is_bot=False),
            outgoing=True,
        )
        self._next_id += 1
        self.messages.append(sent)

        before_len = len(self.messages)
        if self._on_send:
            self._on_send(self, text, sent.id)
        for new_msg in self.messages[before_len:]:
            for cb in list(self._msg_handlers):
                await cb(self, new_msg)
        return sent

    async def get_latest_message_id(self, chat: str | int) -> int:
        alive = [m.id for m in self.messages if m.id not in self.deleted_ids]
        return max(alive, default=0)

    async def get_bot_messages_after(
        self,
        chat: str | int,
        min_message_id: int,
        *,
        limit: int = 10,
    ) -> list[FakeMessage]:
        result = [
            m
            for m in self.messages
            if m.id > min_message_id
            and m.id not in self.deleted_ids
            and not m.outgoing
            and m.from_user.is_bot
        ]
        return result[-limit:]

    async def get_message(self, chat: str | int, message_id: int) -> Optional[FakeMessage]:
        if message_id in self.deleted_ids:
            return None
        for msg in self.messages:
            if msg.id == message_id:
                return msg
        return None

    async def click_inline_button(
        self,
        chat: str | int,
        message_id: int,
        callback_data: str | bytes,
        *,
        timeout: int = 10,
        wait_response: bool = True,
    ) -> Optional[str]:
        raw = callback_data.encode("utf-8") if isinstance(callback_data, str) else callback_data
        self.clicked_callbacks.append((message_id, raw))
        before_len = len(self.messages)
        before_msg = await self.get_message(chat, message_id)
        before_snapshot = (before_msg.text, before_msg.reply_markup) if before_msg else None

        answer = self._on_click(self, message_id, raw) if self._on_click else None

        for new_msg in self.messages[before_len:]:
            for cb in list(self._msg_handlers):
                await cb(self, new_msg)

        after_msg = await self.get_message(chat, message_id)
        if after_msg is not None and (after_msg.text, after_msg.reply_markup) != before_snapshot:
            for cb in list(self._edit_handlers):
                await cb(self, after_msg)

        return answer if wait_response else None

    async def download_media_bytes(self, media: Any) -> Optional[bytes]:
        if isinstance(media, FakeMedia):
            return media.payload
        return None

    async def request_web_app_init_data(
        self,
        bot_username: str,
        web_app_url: str,
        *,
        platform: str = "tdesktop",
        from_bot_menu: bool = True,
    ) -> Optional[str]:
        self.web_app_requests.append((web_app_url, from_bot_menu))
        return self.web_app_init_data

    async def mark_as_read(self, chat: str | int) -> bool:
        self.marked_read_chats.append(chat)
        return True

    def add_message_handler(self, callback: Callable[..., Any]) -> Callable[..., Any]:
        self._msg_handlers.append(callback)
        return callback

    def add_edited_message_handler(self, callback: Callable[..., Any]) -> Callable[..., Any]:
        self._edit_handlers.append(callback)
        return callback

    def remove_handler(self, handler: Any) -> None:
        if handler in self._msg_handlers:
            self._msg_handlers.remove(handler)
        if handler in self._edit_handlers:
            self._edit_handlers.remove(handler)


class FakeVisionRecognizer(VisionRecognizer):
    """按队列返回预设识别结果的 Mock AI 视觉识别器"""

    def __init__(self, replies: list[str | Exception]):
        self._replies = list(replies)
        self.calls: list[tuple[bytes, str, Optional[list[str]]]] = []

    async def recognize(
        self,
        image_data: bytes,
        prompt: str,
        options: Optional[Sequence[str]] = None,
    ) -> str:
        self.calls.append((image_data, prompt, list(options) if options is not None else None))
        if not self._replies:
            return ""
        item = self._replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
