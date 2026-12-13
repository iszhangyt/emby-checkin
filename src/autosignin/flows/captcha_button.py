"""
交互模板 2：验证码 + 按钮选择型（CaptchaButtonFlow）

适用场景：
发送命令 →（可选多级菜单与点击签到）→ 机器人发送静态图或动态 GIF/MP4 验证码并提供候选按钮 →
AI 识别内容并安全匹配对应按钮 → 点击按钮 → 解析结果（支持按需配置重试次数）。
典型服务：终点站 Emby（静态图语义分类，不可重试）以及未来任意动态 GIF/静态图按钮验证码服务。
"""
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
    extract_points,
    match_button_option,
    matches_any,
)
from ..core.result import CheckinResult
from ..providers.media import synthesize_animation_frames
from .base import BaseTelegramHandler


class CaptchaButtonFlow(BaseTelegramHandler):
    """图片/动画验证码 + 候选按钮选择模板基类"""

    signin_command: str = "/checkin"
    menu_path: Sequence[str] = ()
    # 可选前置签到按钮；若发送命令直接返回验证码（如终点站 /checkin），保持 None
    signin_button: Optional[str] = None

    max_retries: int = 1
    alnum_captcha: bool = False
    preprocess_animation: bool = True
    min_captcha_options: int = 2
    ignore_button_keywords: Sequence[str] = ("返回", "菜单", "取消")

    captcha_prompt: str = "请识别验证码图片内容，并从候选选项中选择最匹配的一项。"

    success_patterns: Sequence[str] = (r"签到成功",)
    already_signed_patterns: Sequence[str] = (r"已经签到", r"今[日天]已签")
    retryable_failed_patterns: Sequence[str] = ()
    failed_patterns: Sequence[str] = (r"签到失败", r"验证失败", r"回答错误")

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
        last_error = "验证码验证失败"

        for attempt in range(1, total_attempts + 1):
            if total_attempts > 1:
                self.logger.info("验证码签到尝试 (%d/%d)", attempt, total_attempts)

            # 1. 发送命令并等待机器人回复
            self.logger.info("发送命令: %s -> @%s", self.signin_command, self.bot_username)
            response = await self.session.send_and_wait_reply(
                self.signin_command,
                timeout=self.timeout,
            )
            if response is None:
                last_error = f"发送 {self.signin_command} 后未收到回复"
                if attempt < total_attempts:
                    continue
                return self.timeout_result(last_error)

            # 2. 若需经过菜单或前置签到按钮，先进入验证码阶段
            media_msg: Optional[Any] = None
            button_panel: Optional[Any] = None

            if self.menu_path:
                response = await self.session.navigate_menu(
                    response, self.menu_path, timeout=self.timeout
                )
                if response is None:
                    last_error = "菜单导航失败"
                    continue

            if self.signin_button:
                pre_result = self.classify_response_text(get_message_text(response))
                if pre_result is not None:
                    return pre_result

                trigger_btn = find_inline_button(response, self.signin_button, partial_match=True)
                if trigger_btn is None:
                    return self.error(
                        f"未找到前置签到按钮 '{self.signin_button}'",
                        message=get_message_text(response),
                    )
                outcome = await self.session.click_and_wait_outcome(
                    response,
                    trigger_btn,
                    wait_callback=True,
                    wait_reply=True,
                    callback_is_terminal=lambda ans: self.classify_response_text(ans) is not None,
                    timeout=self.timeout,
                )
                if outcome.callback_answer:
                    cb_result = self.classify_response_text(outcome.callback_answer)
                    if cb_result is not None:
                        return cb_result
                media_msg, button_panel, direct_result = self._resolve_captcha_pair(
                    outcome.new_messages, outcome.edited_message
                )
                if direct_result is not None:
                    return direct_result
            else:
                direct_result = self.classify_response_text(get_message_text(response))
                if direct_result is not None:
                    return direct_result
                media_msg = response
                button_panel = response

            # 3. 校验验证码媒体与候选按钮
            if media_msg is None or button_panel is None:
                last_error = "未获取到验证码媒体或选项面板"
                continue

            media_obj, is_animation = extract_message_media(media_msg)
            if media_obj is None:
                raw_text = get_message_text(media_msg)
                direct = self.classify_response_text(raw_text)
                if direct is not None:
                    return direct
                return self.unknown(raw_text, reason="预期收到验证码图片，但消息不含媒体")

            candidate_buttons = self._filter_captcha_buttons(button_panel)
            if len(candidate_buttons) < self.min_captcha_options:
                last_error = f"候选按钮数量异常（仅 {len(candidate_buttons)} 个）"
                self.logger.warning(last_error)
                continue

            option_texts = [getattr(btn, "text", "") for btn in candidate_buttons]
            self.logger.info("验证码候选按钮: %s", option_texts)

            # 4. 下载媒体并按需对动态图执行帧稳定性合成
            image_bytes = await self.session.download_media_bytes(media_obj)
            if not image_bytes:
                last_error = "无法下载验证码媒体"
                continue

            if is_animation and self.preprocess_animation:
                self.logger.info("检测到动画验证码，正在执行多帧稳定掩码合成...")
                synthesized = synthesize_animation_frames(image_bytes)
                if not synthesized:
                    last_error = "动画验证码帧合成失败"
                    continue
                image_bytes = synthesized

            # 5. 调用 AI 识别并执行防空串安全选项匹配
            try:
                recognized = await self.vision.recognize(
                    image_bytes,
                    self.captcha_prompt,
                    options=option_texts,
                )
            except Exception as exc:
                self.logger.error("AI 识别异常: %s", exc)
                last_error = f"AI 识别失败: {exc}"
                continue

            matched_text = match_button_option(
                recognized,
                option_texts,
                alnum_only=self.alnum_captcha,
            )
            if matched_text is None:
                last_error = f"识别结果 '{recognized}' 无法可靠匹配任何候选按钮: {option_texts}"
                self.logger.warning(last_error)
                continue

            target_btn = next(
                (btn for btn in candidate_buttons if getattr(btn, "text", "") == matched_text),
                None,
            )
            if target_btn is None:
                last_error = f"未找到按钮对象: {matched_text}"
                continue

            # 6. 点击匹配按钮并等待验证结果
            self.logger.info("点击验证码按钮: %s", matched_text)
            click_outcome = await self.session.click_and_wait_outcome(
                button_panel,
                target_btn,
                wait_callback=True,
                wait_reply=True,
                callback_is_terminal=lambda ans: (
                    self.classify_response_text(ans) is not None
                    or (bool(self.retryable_failed_patterns) and matches_any(ans, self.retryable_failed_patterns))
                ),
                timeout=self.timeout,
            )

            result, should_retry = self._evaluate_click_outcome(click_outcome)
            if result is not None:
                return result
            if should_retry:
                last_error = "验证码错误"
                continue

            return self.timeout_result("点击验证码按钮后未收到结果回复")

        return self.failed(
            message=f"验证码签到失败（已尝试 {total_attempts} 次）",
            error=last_error,
        )

    def _filter_captcha_buttons(self, panel_msg: Any) -> list[Any]:
        """过滤掉返回/菜单/取消等导航按钮，仅保留验证码候选按钮"""
        buttons = get_inline_buttons(panel_msg)
        return [
            btn
            for btn in buttons
            if not any(kw in (getattr(btn, "text", "") or "") for kw in self.ignore_button_keywords)
        ]

    def _resolve_captcha_pair(
        self,
        new_messages: list[Any],
        edited_message: Optional[Any],
    ) -> tuple[Optional[Any], Optional[Any], Optional[CheckinResult]]:
        """从点击结果中定位验证码媒体消息和按钮面板消息"""
        media_msg = None
        panel_msg = edited_message

        for msg in new_messages:
            text = get_message_text(msg)
            direct = self.classify_response_text(text)
            if direct is not None:
                return None, None, direct
            media_obj, _ = extract_message_media(msg)
            if media_obj is not None:
                media_msg = msg
            if get_inline_buttons(msg):
                panel_msg = msg

        if edited_message is not None:
            direct = self.classify_response_text(get_message_text(edited_message))
            if direct is not None:
                return None, None, direct

        return media_msg, panel_msg, None

    def _evaluate_click_outcome(self, outcome: Any) -> tuple[Optional[CheckinResult], bool]:
        """解析点击验证码按钮后的响应，返回 (最终结果, 是否应继续重试)"""
        candidate_texts: list[str] = []
        if outcome.callback_answer:
            candidate_texts.append(outcome.callback_answer)
        for msg in reversed(outcome.new_messages):
            text = get_message_text(msg)
            if text:
                candidate_texts.append(text)
        if outcome.edited_message is not None:
            edited_text = get_message_text(outcome.edited_message)
            if edited_text:
                candidate_texts.append(edited_text)

        for text in candidate_texts:
            if self.retryable_failed_patterns and matches_any(text, self.retryable_failed_patterns):
                self.logger.warning("验证码错误，准备重试: %s", text)
                return None, True
            parsed = self.classify_response_text(text)
            if parsed is not None:
                return parsed, False

        if candidate_texts:
            return self.unknown(candidate_texts[0]), False
        return None, False

    def classify_response_text(self, text: str) -> Optional[CheckinResult]:
        """按业务正则归类文本；未命中时返回 None"""
        if not text:
            return None

        if matches_any(text, self.already_signed_patterns):
            _, total = extract_points(text, self.earned_patterns, self.total_patterns)
            return self.already_signed(message=text, total_points=total)

        if matches_any(text, self.failed_patterns):
            return self.failed(message=text, error="验证失败")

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
