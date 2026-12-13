"""
交互模板 1：直接按钮签到型（DirectButtonFlow）

适用场景：
发送命令 →（可选多级菜单）→ 点击签到按钮 → 通过回调弹窗、新消息或消息编辑直接完成签到。
典型服务：Lily Emby 等。
"""
from typing import Optional, Sequence

from ..clients.telegram import find_inline_button, get_inline_buttons, get_message_text
from ..core.matcher import (
    DEFAULT_EARNED_PATTERNS,
    DEFAULT_TOTAL_PATTERNS,
    extract_points,
    matches_any,
)
from ..core.result import CheckinResult
from .base import BaseTelegramHandler


class DirectButtonFlow(BaseTelegramHandler):
    """直接触发/按钮点击签到模板基类"""

    signin_command: str = "/start"
    menu_path: Sequence[str] = ()
    signin_button: str = "签到"
    wait_callback: bool = True

    success_patterns: Sequence[str] = (r"签到成功",)
    already_signed_patterns: Sequence[str] = (r"已经签到", r"今[日天]已签")
    failed_patterns: Sequence[str] = (r"签到失败", r"无权签到")

    earned_patterns: Sequence[str] = DEFAULT_EARNED_PATTERNS
    total_patterns: Sequence[str] = DEFAULT_TOTAL_PATTERNS

    async def checkin(self) -> CheckinResult:
        # 1. 发送命令并等待新回复面板（过滤掉并发到达的无关纯文本系统通知）
        self.logger.info("发送命令: %s -> @%s", self.signin_command, self.bot_username)
        panel_msg = await self.session.send_and_wait_reply(
            self.signin_command,
            timeout=self.timeout,
            predicate=self._is_panel_or_result_message,
        )
        if panel_msg is None:
            return self.timeout_result(f"发送 {self.signin_command} 后未收到机器人面板回复")

        # 2. 若配置了多级菜单，先导航至目标子面板
        if self.menu_path:
            panel_msg = await self.session.navigate_menu(
                panel_msg, self.menu_path, timeout=self.timeout
            )
            if panel_msg is None:
                return self.error("菜单导航失败，未到达签到面板")

        # 3. 查找签到按钮；若未找到，先检查机器人是否已直接返回结果文案
        button = find_inline_button(panel_msg, self.signin_button, partial_match=True)
        if button is None:
            panel_text = get_message_text(panel_msg)
            direct_result = self.classify_response_text(panel_text)
            if direct_result is not None:
                return direct_result
            return self.error(
                f"面板中未找到签到按钮 '{self.signin_button}'",
                message=panel_text,
            )

        # 4. 点击签到按钮并观测回调弹窗、新消息、编辑与删除
        # 注意：部分机器人（如 Lily）首次签到成功时会返回通用弹窗 "✔️ Done!" 并同时发新消息，
        # 因此仅当回调弹窗本身命中已知终态（如已签到/无权/成功）时才提前结束等待。
        self.logger.info("点击签到按钮: %s", getattr(button, "text", self.signin_button))
        outcome = await self.session.click_and_wait_outcome(
            panel_msg,
            button,
            wait_callback=self.wait_callback,
            wait_reply=True,
            callback_is_terminal=lambda ans: self.classify_response_text(ans, from_callback=True) is not None,
            timeout=self.timeout,
        )

        # 5. 优先处理命中已知终态的回调弹窗（如“您今天已经签到过了”、“您无权签到”）
        if outcome.callback_answer:
            self.logger.info("收到回调弹窗: %s", outcome.callback_answer)
            cb_result = self.classify_response_text(outcome.callback_answer, from_callback=True)
            if cb_result is not None:
                return cb_result
            self.logger.debug("回调弹窗 '%s' 为非终态提示，继续解析新消息/编辑消息", outcome.callback_answer)

        # 6. 依次检查新到达消息与被编辑后的原消息
        candidate_texts: list[str] = []
        for msg in reversed(outcome.new_messages):
            text = get_message_text(msg)
            if text:
                candidate_texts.append(text)
        if outcome.edited_message is not None:
            edited_text = get_message_text(outcome.edited_message)
            if edited_text:
                candidate_texts.append(edited_text)

        for text in candidate_texts:
            parsed = self.classify_response_text(text)
            if parsed is not None:
                return parsed

        if candidate_texts:
            return self.unknown(candidate_texts[0])

        if outcome.callback_answer:
            return self.unknown(outcome.callback_answer, reason="无法识别回调弹窗含义")

        if outcome.message_deleted:
            return self.unknown(
                "",
                reason="原签到面板已被删除，但超时未收到机器人结果消息（拒绝盲目判成功）",
            )

        return self.timeout_result("点击签到按钮后未收到任何响应")

    def _is_panel_or_result_message(self, msg: object) -> bool:
        """判断回复是否为带按钮面板或已知签到结果，避免被无关系统推送截胡"""
        if get_inline_buttons(msg):
            return True
        return self.classify_response_text(get_message_text(msg)) is not None

    def classify_response_text(
        self,
        text: str,
        *,
        from_callback: bool = False,
    ) -> Optional[CheckinResult]:
        """按业务正则将文本归类为明确结果；未命中任何已知模式时返回 None"""
        if not text:
            return None

        if matches_any(text, self.failed_patterns):
            return self.failed(message=text, error=self.extract_failure_reason(text))

        if matches_any(text, self.already_signed_patterns):
            _, total = extract_points(text, self.earned_patterns, self.total_patterns)
            return self.already_signed(message=text, total_points=total)

        if matches_any(text, self.success_patterns):
            earned, total = extract_points(text, self.earned_patterns, self.total_patterns)
            self.logger.info(
                "签到成功! 获得=%s %s, 当前总计=%s %s",
                earned,
                self.points_unit,
                total,
                self.points_unit,
            )
            return self.success(message=text, points_earned=earned, total_points=total)

        return None

    def extract_failure_reason(self, text: str) -> str:
        """从失败文本中提炼简短原因（子类可按需覆盖）"""
        return text.splitlines()[0][:80] if text else "签到失败"
