"""
交互模板 3：验证码 + 文本回复型（CaptchaTextFlow）

适用场景：
发送命令 →（可选多级菜单）→ 点击签到按钮 → 收到图片验证码 →
AI 识别验证码文字 → 直接向机器人发送文本 → 解析结果（支持可配置重试）。
典型服务：Peach Emby 等。
"""
import asyncio
from typing import Optional, Sequence

from ..clients.telegram import extract_message_media, find_inline_button, get_message_text
from ..core.matcher import (
    DEFAULT_EARNED_PATTERNS,
    DEFAULT_TOTAL_PATTERNS,
    clean_alnum,
    extract_points,
    matches_any,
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

    async def checkin(self) -> CheckinResult:
        if self.vision is None:
            return self.error("未配置 AI API Key，无法识别图片验证码")

        total_attempts = self._effective_max_retries()
        last_error = "验证码签到失败"

        for attempt in range(1, total_attempts + 1):
            self.logger.info("文本验证码签到尝试 (%d/%d)", attempt, total_attempts)

            # 1. 发送命令调出面板
            panel_msg = await self.session.send_and_wait_reply(
                self.signin_command,
                timeout=self.timeout,
            )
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

            # 3a. 回调弹窗优先判定
            if outcome.callback_answer:
                cb_result = self.classify_response_text(outcome.callback_answer)
                if cb_result is not None:
                    return cb_result

            # 3b. 查找验证码媒体消息；若无媒体则检查编辑/新消息是否已直接告知“已签到”或结果
            captcha_msg = self._find_captcha_message(outcome.new_messages)
            if captcha_msg is None:
                for msg in reversed(outcome.new_messages):
                    direct = self.classify_response_text(get_message_text(msg))
                    if direct is not None:
                        return direct
                if outcome.edited_message is not None:
                    edited_text = get_message_text(outcome.edited_message)
                    direct = self.classify_response_text(edited_text)
                    if direct is not None:
                        return direct
                    if edited_text:
                        return self.unknown(edited_text, reason="点击签到后未收到验证码且无法识别编辑文案")

                last_error = "点击签到后未收到验证码图片"
                if attempt < total_attempts:
                    await asyncio.sleep(self.retry_delay)
                continue

            # 4. 下载并识别验证码
            media_obj, is_animation = extract_message_media(captcha_msg)
            if media_obj is None:
                last_error = "验证码消息缺少媒体"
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
                    continue
                image_bytes = synthesized

            try:
                raw_code = await self.vision.recognize(image_bytes, self.captcha_prompt)
            except Exception as exc:
                self.logger.error("AI 识别异常: %s", exc)
                last_error = f"AI 识别失败: {exc}"
                if attempt < total_attempts:
                    await asyncio.sleep(self.retry_delay)
                continue

            captcha_text = clean_alnum(raw_code) if self.alnum_only else raw_code.strip()
            if not captcha_text:
                last_error = f"AI 未识别出有效验证码字符 (原始返回: {raw_code!r})"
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
                last_error = "验证码错误"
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
        # 若提示文案变动，兜底返回任意带媒体的新消息
        for msg in reversed(messages):
            media_obj, _ = extract_message_media(msg)
            if media_obj is not None:
                return msg
        return None

    def classify_response_text(self, text: str) -> Optional[CheckinResult]:
        """按业务正则归类文本；未命中任何已知模式时返回 None"""
        if not text:
            return None

        if matches_any(text, self.already_signed_patterns):
            _, total = extract_points(text, self.earned_patterns, self.total_patterns)
            return self.already_signed(message=text, total_points=total)

        if matches_any(text, self.failed_patterns):
            return self.failed(message=text, error="签到失败")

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
