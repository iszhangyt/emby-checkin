"""
交互模板 3：验证码 + 文本回复型（CaptchaTextFlow）

适用场景：
发送命令 →（可选多级菜单）→ 点击签到按钮 → 收到图片验证码 →
AI 识别验证码文字 → 直接向机器人发送文本 → 解析结果（支持可配置重试）。
典型服务：Peach Emby 等。
"""
import asyncio
from typing import Any, Optional, Sequence

from ..clients.telegram import (
    extract_message_media,
    find_inline_button,
    get_inline_buttons,
    get_message_text,
)
from ..core.matcher import (
    DEFAULT_EARNED_PATTERNS,
    DEFAULT_TOTAL_PATTERNS,
    clean_alnum,
    extract_points,
    matches_any,
    truncate_text,
)
from ..core.result import CheckinResult
from ..providers.media import synthesize_animation_frames
from .base import BaseTelegramHandler


class CaptchaTextFlow(BaseTelegramHandler):
    """图片验证码 + 发送文本回复模板基类"""

    signin_command: str = "/start"
    menu_path: Sequence[str] = ()
    signin_button: str = "签到"
    max_retries: int = 3
    retry_delay: float = 1.5
    alnum_only: bool = True
    preprocess_animation: bool = True
    expected_captcha_length: Optional[int] = None
    max_vision_attempts_per_image: int = 1
    _last_panel_msg: Optional[Any] = None

    captcha_prompt: str = (
        "这是一个验证码图片，请识别图片中的字母和数字。"
        "只返回验证码字符本身，不要有任何空格或多余解释。"
    )
    captcha_hint_patterns: Sequence[str] = (r"验证码",)

    success_patterns: Sequence[str] = (r"签到成功",)
    already_signed_patterns: Sequence[str] = (r"已经签到", r"今[日天]已签")
    captcha_error_patterns: Sequence[str] = (r"验证码错误",)
    failed_patterns: Sequence[str] = (r"签到失败",)

    earned_patterns: Sequence[str] = DEFAULT_EARNED_PATTERNS
    total_patterns: Sequence[str] = DEFAULT_TOTAL_PATTERNS

    def _effective_max_retries(self) -> int:
        raw = self.options.get("max_retries", self.max_retries)
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            return max(1, self.max_retries)

    def extract_extra_info(self, text: str) -> dict[str, str]:
        """子类可覆盖此方法，从成功/已签到响应文本中提取结构化附加字段"""
        return {}

    def extract_failure_reason(self, text: str) -> str:
        """子类可覆盖此方法，从明确失败响应中提炼简明错误原因"""
        return "签到失败"

    def build_length_retry_prompt(self, previous_text: str) -> str:
        """当识别结果长度不符合预期时，构造针对同一张图片的纠偏复认提示词"""
        return (
            f"{self.captcha_prompt}\n\n"
            f"注意：上一次识别得到了 {len(previous_text)} 个字符（{previous_text}），"
            f"但该验证码严格恰好包含 {self.expected_captcha_length} 个字符，"
            f"请重新仔细检查是否有相邻字符重叠粘连或被漏认/多认，只输出最终的 "
            f"{self.expected_captcha_length} 个字符。"
        )

    async def _recognize_captcha(self, image_bytes: bytes) -> tuple[Optional[str], Optional[str]]:
        """
        识别验证码图片并执行可选的长度校验与单图复认

        Returns:
            (captcha_text, error_reason)
        """
        if self.vision is None:
            return None, "未配置 AI 视觉识别器"

        has_expected_len = (
            self.expected_captcha_length is not None and self.expected_captcha_length > 0
        )
        max_calls = max(1, self.max_vision_attempts_per_image) if has_expected_len else 1

        prompt = self.captcha_prompt
        last_error = "AI 未识别出有效验证码字符"

        for vision_attempt in range(1, max_calls + 1):
            try:
                raw_code = await self.vision.recognize(image_bytes, prompt)
            except Exception as exc:
                self.logger.error("AI 识别异常: %s", exc)
                return None, f"AI 识别失败: {exc}"

            captcha_text = clean_alnum(raw_code) if self.alnum_only else raw_code.strip()
            if not captcha_text:
                last_error = f"AI 未识别出有效验证码字符 (原始返回: {raw_code!r})"
                if vision_attempt < max_calls:
                    continue
                return None, last_error

            if has_expected_len and len(captcha_text) != self.expected_captcha_length:
                last_error = (
                    f"验证码长度不符（期望 {self.expected_captcha_length} 位，"
                    f"实际识别为 {len(captcha_text)} 位: {captcha_text}）"
                )
                if vision_attempt < max_calls:
                    self.logger.warning(
                        "%s，正在对当前验证码图片执行第 %d/%d 次复认...",
                        last_error,
                        vision_attempt + 1,
                        max_calls,
                    )
                    prompt = self.build_length_retry_prompt(captcha_text)
                    continue
                self.logger.warning("%s，放弃本次识别并刷新验证码", last_error)
                return None, last_error

            return captcha_text, None

        return None, last_error

    async def _open_panel_message(self, *, timeout: Optional[int] = None) -> Optional[Any]:
        """发送入口命令获取面板；若触发残留验证码会话退出，自动补发一次入口命令"""
        effective_timeout = timeout or self.timeout
        panel_msg = await self.session.send_and_wait_reply(
            self.signin_command,
            timeout=effective_timeout,
        )
        if panel_msg is None:
            return None

        panel_text = get_message_text(panel_msg)
        if not get_inline_buttons(panel_msg) and matches_any(
            panel_text, self.captcha_error_patterns
        ):
            self.logger.info(
                "发送 %s 时清理了历史遗留的验证码等待会话（%s），自动重新唤起主面板...",
                self.signin_command,
                panel_text,
            )
            panel_msg = await self.session.send_and_wait_reply(
                self.signin_command,
                timeout=effective_timeout,
            )

        return panel_msg

    async def checkin(self) -> CheckinResult:
        if self.vision is None:
            return self.error("未配置 AI API Key，无法识别图片验证码")

        self._last_panel_msg: Optional[Any] = None
        total_attempts = self._effective_max_retries()
        last_error = "验证码签到失败"

        for attempt in range(1, total_attempts + 1):
            self._last_panel_msg = None
            self.logger.info("文本验证码签到尝试 (%d/%d)", attempt, total_attempts)

            # 1. 发送命令调出面板（兼容自动恢复残留验证码等待会话）
            panel_msg = await self._open_panel_message()
            if panel_msg is None:
                last_error = f"发送 {self.signin_command} 后未收到面板回复"
                if attempt < total_attempts:
                    await asyncio.sleep(self.retry_delay)
                    continue
                return self.timeout_result(last_error)

            # 2. 可选多级菜单导航
            if self.menu_path:
                panel_msg = await self.session.navigate_menu(
                    panel_msg, self.menu_path, timeout=self.timeout
                )
                if panel_msg is None:
                    last_error = "菜单导航失败"
                    if attempt < total_attempts:
                        await asyncio.sleep(self.retry_delay)
                    continue

            # 3. 查找并点击签到按钮
            button = find_inline_button(panel_msg, self.signin_button, partial_match=True)
            if button is None:
                panel_text = get_message_text(panel_msg)
                direct = self.classify_response_text(panel_text)
                if direct is not None:
                    return direct
                last_error = f"未找到签到按钮 '{self.signin_button}'"
                if attempt < total_attempts:
                    await asyncio.sleep(self.retry_delay)
                continue

            self.logger.info("点击签到按钮: %s", getattr(button, "text", self.signin_button))
            outcome = await self.session.click_and_wait_outcome(
                panel_msg,
                button,
                wait_callback=True,
                wait_reply=True,
                callback_is_terminal=lambda ans: self.classify_response_text(ans) is not None,
                timeout=self.timeout,
            )

            # 记录未被删除的最新面板消息（如重复签到原地编辑且保留按钮时，可供后置补查直接复用）
            if not outcome.message_deleted:
                self._last_panel_msg = outcome.edited_message or panel_msg
            else:
                self._last_panel_msg = None

            # 3a. 回调弹窗优先判定
            if outcome.callback_answer:
                cb_result = self.classify_response_text(outcome.callback_answer)
                if cb_result is not None:
                    return cb_result

            # 3b. 先判定新消息是否已直接给出业务终态（防范带封面图的“已签到/封禁”新消息被误当成验证码）
            for msg in reversed(outcome.new_messages):
                direct = self.classify_response_text(get_message_text(msg))
                if direct is not None:
                    return direct

            # 3c. 再查找验证码媒体消息；若无验证码则检查编辑或新消息是否含未知回复文案
            captcha_msg = self._find_captcha_message(outcome.new_messages)
            if captcha_msg is None:
                if outcome.edited_message is not None:
                    edited_text = get_message_text(outcome.edited_message)
                    direct = self.classify_response_text(edited_text)
                    if direct is not None:
                        return direct
                    if edited_text:
                        return self.unknown(edited_text, reason="点击签到后未收到验证码且无法识别编辑文案")

                for msg in reversed(outcome.new_messages):
                    new_text = get_message_text(msg)
                    if new_text:
                        return self.unknown(new_text, reason="点击签到后未收到验证码且无法识别新消息文案")

                last_error = "点击签到后未收到验证码图片"
                if attempt < total_attempts:
                    await asyncio.sleep(self.retry_delay)
                continue

            # 4. 下载并识别验证码
            media_obj, is_animation = extract_message_media(captcha_msg)
            if media_obj is None:
                last_error = "验证码消息缺少媒体"
                if attempt < total_attempts:
                    await asyncio.sleep(self.retry_delay)
                continue

            image_bytes = await self.session.download_media_bytes(media_obj)
            if not image_bytes:
                last_error = "下载验证码图片失败"
                if attempt < total_attempts:
                    await asyncio.sleep(self.retry_delay)
                continue

            if is_animation and self.preprocess_animation:
                synthesized = synthesize_animation_frames(image_bytes)
                if not synthesized:
                    last_error = "动画验证码合成失败"
                    if attempt < total_attempts:
                        await asyncio.sleep(self.retry_delay)
                    continue
                image_bytes = synthesized

            captcha_text, recognize_err = await self._recognize_captcha(image_bytes)
            if not captcha_text:
                last_error = recognize_err or "AI 未识别出有效验证码字符"
                if attempt < total_attempts:
                    await asyncio.sleep(self.retry_delay)
                continue

            # 5. 发送验证码文本并等待机器人新回复
            self.logger.info("发送识别到的验证码: %s", captcha_text)
            result_msg = await self.session.send_and_wait_reply(
                captcha_text,
                timeout=self.timeout,
            )
            if result_msg is None:
                last_error = "发送验证码后等待回复超时"
                if attempt < total_attempts:
                    await asyncio.sleep(self.retry_delay)
                    continue
                return self.timeout_result(last_error)

            result_text = get_message_text(result_msg)
            if matches_any(result_text, self.captcha_error_patterns):
                self.logger.warning("尝试 %d/%d 验证码错误: %s", attempt, total_attempts, result_text)
                last_error = truncate_text(result_text, 60) or "验证码错误"
                if attempt < total_attempts:
                    await asyncio.sleep(self.retry_delay)
                continue

            parsed = self.classify_response_text(result_text)
            if parsed is not None:
                return parsed

            return self.unknown(result_text)

        return self.failed(
            message=f"签到失败（已重试 {total_attempts} 次）",
            error=last_error,
        )

    def _find_captcha_message(self, messages: list) -> Optional[object]:
        """在点击后到达的新消息中寻找带媒体的验证码消息"""
        for msg in reversed(messages):
            media_obj, _ = extract_message_media(msg)
            if media_obj is None:
                continue
            text = get_message_text(msg)
            if not self.captcha_hint_patterns or matches_any(text, self.captcha_hint_patterns):
                return msg
        # 若机器人发送了无说明文字的纯图验证码，兜底返回无内联按钮的纯媒体新消息
        # （有明确说明文字但未命中 captcha_hint_patterns 的带图消息不盲目送 AI，交由上层报 UNKNOWN）
        for msg in reversed(messages):
            media_obj, _ = extract_message_media(msg)
            if media_obj is not None and not get_message_text(msg) and not get_inline_buttons(msg):
                return msg
        return None

    def classify_response_text(self, text: str) -> Optional[CheckinResult]:
        """按业务正则归类文本；未命中任何已知模式时返回 None"""
        if not text:
            return None

        if matches_any(text, self.already_signed_patterns):
            _, total = extract_points(text, self.earned_patterns, self.total_patterns)
            extra = self.extract_extra_info(text)
            return self.already_signed(message=text, total_points=total, extra_info=extra)

        if matches_any(text, self.failed_patterns):
            return self.failed(message=text, error=self.extract_failure_reason(text))

        if matches_any(text, self.success_patterns):
            earned, total = extract_points(text, self.earned_patterns, self.total_patterns)
            extra = self.extract_extra_info(text)
            self.logger.info(
                "签到成功! 获得=%s %s, 当前总计=%s %s",
                earned,
                self.points_unit,
                total,
                self.points_unit,
            )
            return self.success(
                message=text,
                points_earned=earned,
                total_points=total,
                extra_info=extra,
            )

        return None
