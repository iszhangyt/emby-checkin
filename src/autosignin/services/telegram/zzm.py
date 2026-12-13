"""
这只猫 Emby（娘口三三 / ZZM）双签到服务

交互模式：双通道签到组合型（Bot 面板算术验证按钮签到 + Mini App 用户中心 API 签到）
机器人：@zzmeb_bot
Mini App：https://user.covh.eu.org/mini
详细流程文档：doc/zzm.md

流程（已于 2026-12-14 完成双通道首次签到、重复签到与余额同步全链路现场实测）：
1. 通道 A（Bot 面板签到）：
   - 发送 `/start` 调出带图主面板（同步提取 `🌐 MINIAPP` 按钮上的最新 web_app_url）；
   - 点击 `🎯 签到`（`callback_data="checkin"`）：
     - 若已签到，通过回调弹窗直接返回 `⭕ 您今天已经签到过了！`；
     - 若未签到，机器人下发纯文本算术验证题消息（2 分钟有效、每题限选 1 次），
       本地安全解析计算答案并精准点击对应答案按钮；
     - 点击后收到非终态过渡弹窗 `答案正确，正在签到…`，随后原验证消息被原地编辑为
       `🎉 签到成功 | X 猫币 / 💴 当前持有 | Y 猫币`。
2. 通道 B（Mini App 用户中心签到）：
   - 通过 `RequestWebView(from_bot_menu=False)` 静默获取 `tgWebAppData`（`initData`）；
   - 调用 `POST /api/auth/telegram` 换取会话 Cookie（局部保存、不污染共享 HTTP 客户端）；
   - 调用 `GET /api/user/profile` 预查今日网页签到状态（`checkedInToday`）、余额与到期信息；
   - 若未签到，调用 `POST /api/user/checkin`（禁用状态码自动重试）完成网页签到，按
     `data.awardedNow` 精确区分首次获益与重复签到。
3. 双通道结果聚合：
   - 双通道均达成目标时累加本次新获猫币、保留最新余额并在 `extra_info["双签"]` 展示明细；
   - 若任一通道失败/超时/异常/未知，严格向上暴露失败状态并在 `extra_info["双签"]` 标注双侧明细，
     绝不掩盖局部失败或兜底假成功；
4. 后置补查（`post_checkin_enrich`）：
   - 优先零成本复用 Mini App 档案中的余额、到期时间与账号异常状态；
   - 仅在缺失关键字段（如 `mode="bot"` 重复签到无余额）时发送 `/myinfo` 补查，失败静默降级。
"""
import ast
from dataclasses import dataclass
import operator
import re
from typing import Any, Optional, Sequence
from urllib.parse import urlparse

import httpx

from ...clients.telegram import (
    find_inline_button,
    get_inline_buttons,
    get_message_text,
)
from ...core.matcher import (
    extract_first_int,
    extract_points,
    matches_any,
    truncate_text,
)
from ...core.registry import register_service
from ...core.result import CheckinResult, CheckinStatus
from ...flows.base import BaseTelegramHandler

# 支持的安全二元算术运算符（仅用于本地计算 Bot 下发的纯文本算术题）
_SAFE_BIN_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
}

# 匹配同行算术题表达式（如 "4 + 5 = ?"、"(4 + 5) × 2 = ？"、"18 ÷ 3 ="），
# 要求等号后必须为问号或行尾（拒绝 "4 + 5 = 9" 等已给答案的普通等式），且禁止跨行误拼数字
_MATH_EXPR_RE = re.compile(
    r"([(\（]*[ \t]*-?\d+(?:[ \t]*[)\）]*[ \t]*[+\-*/×xX÷＋－＊／][ \t]*[(\（]*[ \t]*-?\d+[ \t]*[)\）]*)+)[ \t]*[=＝][ \t]*(?:[?？]|$|\r?\n)"
)


@dataclass
class _ChannelOutcome:
    """单个签到通道（Bot 面板或 Mini App 网页）的结构化执行结果"""

    channel_label: str
    status: CheckinStatus
    message: str = ""
    points_earned: Optional[int] = None
    total_points: Optional[int] = None
    error: Optional[str] = None

    @property
    def is_ok(self) -> bool:
        return self.status in (CheckinStatus.SUCCESS, CheckinStatus.ALREADY_SIGNED)

    def short_badge(self) -> str:
        """生成用于 extra_info['双签'] 的紧凑状态标识"""
        if self.status == CheckinStatus.SUCCESS:
            if self.points_earned is not None:
                return f"{self.channel_label}+{self.points_earned}"
            return f"{self.channel_label}成功"
        if self.status == CheckinStatus.ALREADY_SIGNED:
            return f"{self.channel_label}已签"
        if self.status == CheckinStatus.TIMEOUT:
            return f"{self.channel_label}超时"
        if self.status == CheckinStatus.UNKNOWN:
            return f"{self.channel_label}未知"
        if self.status == CheckinStatus.ERROR:
            return f"{self.channel_label}异常"
        return f"{self.channel_label}失败"


@register_service("zzm", channel="telegram")
class ZzmHandler(BaseTelegramHandler):
    """这只猫 Emby（娘口三三）双签到处理器"""

    points_unit = "猫币"
    signin_command = "/start"
    signin_button = "签到"
    info_command = "/myinfo"
    default_web_app_url = "https://user.covh.eu.org/mini"
    default_api_base = "https://user.covh.eu.org"
    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )

    # Bot 通道状态判定与积分提取规则（判定顺序严格遵循 failed -> already -> success）
    bot_success_patterns: Sequence[str] = (
        r"签到成功",
        r"获得[^\d\n]*\d+\s*猫币",
    )
    bot_already_patterns: Sequence[str] = (
        r"今天已经签到过了",
        r"已经签到",
        r"今[日天]已签",
    )
    bot_failed_patterns: Sequence[str] = (
        r"无权签到",
        r"您无权",
        r"签到失败",
        r"答错了?",
        r"答案错误",
        r"回答错误",
        r"验证失败",
        r"题目已过期",
        r"验证已过期",
        r"验证已失效",
        r"已过期",
        r"已失效",
        r"已选择过",
        r"重复选择",
    )
    bot_earned_patterns: Sequence[str] = (
        r"签到成功[^\d\n]*(\d+)\s*猫币",
        r"获得[^\d\n]*(\d+)\s*猫币",
    )
    bot_total_patterns: Sequence[str] = (
        r"当前持有[^\d\n]*(\d+)\s*猫币",
    )

    # /myinfo 独有识别关键字（避开“到期时间”，防止命中【到期检测】系统推送）
    info_keywords = ("持有猫币", "积分猫币", "当前状态", "识别のID")
    info_balance_patterns = (
        r"持有猫币[^\d\n]*(\d+)",
        r"积分猫币[^\d\n]*(\d+)",
    )
    info_expire_pattern = r"到期时间\s*[|｜：:]\s*(\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?)"
    info_status_pattern = r"当前状态\s*[|｜：:]\s*([^\n]+)"

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._discovered_web_app_url: Optional[str] = None
        self._miniapp_profile: Optional[dict[str, Any]] = None
        self._has_custom_web_app_url = False
        self._has_custom_api_base = False

        self.web_app_url = self.default_web_app_url
        self.api_base = self.default_api_base

        custom_web_app = str(self.options.get("web_app_url") or "").strip().rstrip("/")
        if _is_valid_http_url(custom_web_app):
            self.web_app_url = custom_web_app
            self.api_base = _extract_origin(custom_web_app) or self.default_api_base
            self._has_custom_web_app_url = True

        custom_api_base = str(self.options.get("api_base") or "").strip().rstrip("/")
        if _is_valid_http_url(custom_api_base):
            self.api_base = custom_api_base
            self._has_custom_api_base = True

        # 纯 Mini App 模式不向 Bot 聊天窗口发消息，不强行将未读私聊标为已读（对齐 MiniAppApiFlow）
        self.mark_read_on_finish = _parse_mode(self.options.get("mode", "both")) != "miniapp"

    async def run(self) -> CheckinResult:
        """执行完整双签到生命周期，并在结束时清理内存中的临时状态"""
        self._discovered_web_app_url = None
        self._miniapp_profile = None
        try:
            return await super().run()
        finally:
            self._discovered_web_app_url = None
            self._miniapp_profile = None

    async def checkin(self) -> CheckinResult:
        raw_mode = self.options.get("mode", "both")
        mode = _parse_mode(raw_mode)
        if str(raw_mode or "both").strip().lower() not in ("both", "bot", "miniapp"):
            self.logger.warning("未知 ZZM 签到模式 mode=%r，回退为 both", raw_mode)
        enrich_info = _parse_bool(self.options.get("enrich_info", True), default=True)

        bot_outcome: Optional[_ChannelOutcome] = None
        mini_outcome: Optional[_ChannelOutcome] = None

        if mode in ("both", "bot"):
            try:
                bot_outcome = await self._run_bot_checkin()
            except Exception as exc:
                self.logger.exception("ZZM 面板签到通道发生未捕获异常")
                bot_outcome = _ChannelOutcome(
                    channel_label="面板",
                    status=CheckinStatus.ERROR,
                    error=str(exc),
                )

        if mode in ("both", "miniapp"):
            try:
                mini_outcome = await self._run_miniapp_checkin()
            except Exception as exc:
                self.logger.exception("ZZM Mini App 签到通道发生未捕获异常")
                mini_outcome = _ChannelOutcome(
                    channel_label="网页",
                    status=CheckinStatus.ERROR,
                    error=str(exc),
                )

        if mode == "bot":
            assert bot_outcome is not None
            return self._single_outcome_to_result(bot_outcome, enrich_info=enrich_info)

        if mode == "miniapp":
            assert mini_outcome is not None
            return self._single_outcome_to_result(mini_outcome, enrich_info=enrich_info)

        assert bot_outcome is not None and mini_outcome is not None
        return self._merge_dual_outcomes(bot_outcome, mini_outcome, enrich_info=enrich_info)

    # ==================== 通道 A：Bot 面板算术验证签到 ====================

    async def _run_bot_checkin(self) -> _ChannelOutcome:
        self.logger.info("发送命令: %s -> @%s", self.signin_command, self.bot_username)
        panel_msg = await self.session.send_and_wait_reply(
            self.signin_command,
            timeout=self.timeout,
            predicate=self._is_panel_or_result_message,
        )
        if panel_msg is None:
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.TIMEOUT,
                error=f"发送 {self.signin_command} 后未收到机器人面板回复",
            )

        # 顺手提取主面板中的 Mini App 地址，便于站点换域名时自动适配
        discovered_url = _extract_web_app_url(panel_msg)
        if discovered_url:
            self._discovered_web_app_url = discovered_url

        button = find_inline_button(panel_msg, self.signin_button, partial_match=True)
        if button is None:
            panel_text = get_message_text(panel_msg)
            direct = self._classify_bot_text(panel_text)
            if direct is not None:
                return direct
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.ERROR,
                message=panel_text,
                error=f"主面板中未找到签到按钮 '{self.signin_button}'",
            )

        self.logger.info("点击面板签到按钮: %s", getattr(button, "text", self.signin_button))
        outcome = await self.session.click_and_wait_outcome(
            panel_msg,
            button,
            wait_callback=True,
            wait_reply=True,
            callback_is_terminal=lambda ans: self._classify_bot_text(ans) is not None,
            timeout=self.timeout,
        )

        # 1. 优先处理命中终态的回调弹窗（如“⭕ 您今天已经签到过了！”）
        if outcome.callback_answer:
            self.logger.info("收到面板签到回调弹窗: %s", outcome.callback_answer)
            cb_classified = self._classify_bot_text(outcome.callback_answer)
            if cb_classified is not None:
                return cb_classified

        # 2. 检查是否下发了纯文本算术验证题（最常见的首次签到流程）
        candidate_msgs = list(reversed(outcome.new_messages))
        if outcome.edited_message is not None:
            candidate_msgs.append(outcome.edited_message)

        for msg in candidate_msgs:
            if _is_math_challenge_message(msg):
                return await self._solve_math_challenge(msg)

        # 3. 兼容直接返回结果文案（若未来取消算术题验证）
        candidate_texts = [get_message_text(m) for m in candidate_msgs if get_message_text(m)]
        for text in candidate_texts:
            parsed = self._classify_bot_text(text)
            if parsed is not None:
                return parsed

        if candidate_texts:
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(candidate_texts[0], 200),
                error="无法识别面板签到回复内容",
            )

        if outcome.callback_answer:
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(outcome.callback_answer, 200),
                error="无法识别面板回调弹窗含义",
            )

        if outcome.message_deleted:
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.UNKNOWN,
                error="签到面板已被删除但未收到结果消息（拒绝盲目判成功）",
            )

        return _ChannelOutcome(
            channel_label="面板",
            status=CheckinStatus.TIMEOUT,
            error="点击面板签到按钮后未收到任何响应",
        )

    async def _solve_math_challenge(self, challenge_msg: Any) -> _ChannelOutcome:
        """解析并点击 Bot 下发的纯文本算术验证题答案按钮"""
        challenge_text = get_message_text(challenge_msg)
        answer = solve_math_expression(challenge_text)
        if answer is None:
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(challenge_text, 200),
                error="无法解析签到算术验证码表达式",
            )

        answer_btn = _find_answer_button(challenge_msg, answer)
        if answer_btn is None:
            options = [getattr(btn, "text", "") for btn in get_inline_buttons(challenge_msg)]
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.FAILED,
                message=truncate_text(challenge_text, 200),
                error=f"算术题答案 {answer} 未命中任何选项按钮 {options}",
            )

        self.logger.info("识别签到算术题答案=%s，点击选项按钮: %s", answer, getattr(answer_btn, "text", ""))
        # 注意：答对后的弹窗为过渡提示“答案正确，正在签到…”，不能当作终态提前返回
        outcome = await self.session.click_and_wait_outcome(
            challenge_msg,
            answer_btn,
            wait_callback=True,
            wait_reply=True,
            callback_is_terminal=lambda ans: self._classify_bot_text(ans) is not None,
            timeout=self.timeout,
        )

        # 优先收集被编辑后的验证消息与新到达消息（答对时机器人会原地编辑原题消息为成功结果）
        candidate_texts: list[str] = []
        if outcome.edited_message is not None:
            edited_text = get_message_text(outcome.edited_message)
            if edited_text:
                candidate_texts.append(edited_text)
        for msg in reversed(outcome.new_messages):
            text = get_message_text(msg)
            if text:
                candidate_texts.append(text)

        for text in candidate_texts:
            parsed = self._classify_bot_text(text)
            if parsed is not None:
                return parsed

        # 兜底检查终态回调弹窗（如答错或超时弹窗）
        if outcome.callback_answer:
            cb_parsed = self._classify_bot_text(outcome.callback_answer)
            if cb_parsed is not None:
                return cb_parsed

        if candidate_texts:
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(candidate_texts[0], 200),
                error="点击算术题答案后收到无法识别的消息",
            )

        if outcome.callback_answer:
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(outcome.callback_answer, 200),
                error="点击算术题答案后未收到终态签到结果",
            )

        return _ChannelOutcome(
            channel_label="面板",
            status=CheckinStatus.TIMEOUT,
            error="点击算术题答案后等待签到结果超时",
        )

    def _is_panel_or_result_message(self, msg: Any) -> bool:
        """过滤非面板/非结果的并发异步推送（如【到期检测】）"""
        if get_inline_buttons(msg):
            return True
        return self._classify_bot_text(get_message_text(msg)) is not None

    def _classify_bot_text(self, text: str) -> Optional[_ChannelOutcome]:
        """将 Bot 回调弹窗或消息文本归类为明确状态；优先级严格为 failed -> already -> success"""
        if not text:
            return None

        if matches_any(text, self.bot_failed_patterns):
            reason = text.splitlines()[0][:80]
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.FAILED,
                message=text,
                error=reason,
            )

        if matches_any(text, self.bot_already_patterns):
            _, total = extract_points(text, self.bot_earned_patterns, self.bot_total_patterns)
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.ALREADY_SIGNED,
                message=text,
                total_points=total,
            )

        if matches_any(text, self.bot_success_patterns):
            earned, total = extract_points(text, self.bot_earned_patterns, self.bot_total_patterns)
            self.logger.info("ZZM 面板签到成功! 获得=%s 猫币, 当前持有=%s 猫币", earned, total)
            return _ChannelOutcome(
                channel_label="面板",
                status=CheckinStatus.SUCCESS,
                message=text,
                points_earned=earned,
                total_points=total,
            )

        return None

    # ==================== 通道 B：Mini App 用户中心 API 签到 ====================

    def _resolve_miniapp_endpoints(self) -> tuple[str, str]:
        """确定本次 Mini App 的 web_app_url 与 api_base（支持面板自动发现与配置覆盖）"""
        web_app_url = self.web_app_url
        if not self._has_custom_web_app_url and self._discovered_web_app_url:
            web_app_url = self._discovered_web_app_url

        api_base = self.api_base
        if not self._has_custom_api_base:
            origin = _extract_origin(web_app_url)
            if origin:
                api_base = origin

        return web_app_url, api_base

    async def _run_miniapp_checkin(self) -> _ChannelOutcome:
        web_app_url, api_base = self._resolve_miniapp_endpoints()
        # 清理共享 HTTP 客户端中该域名可能残留的旧会话 Cookie，防止多账号串 Cookie
        _clear_domain_cookies(self.http, api_base)
        try:
            return await self._run_miniapp_checkin_isolated(web_app_url, api_base)
        finally:
            _clear_domain_cookies(self.http, api_base)

    async def _run_miniapp_checkin_isolated(self, web_app_url: str, api_base: str) -> _ChannelOutcome:
        self.logger.info("正在获取 ZZM Mini App 认证数据: @%s", self.bot_username)
        init_data = await self.session.request_web_app_init_data(
            web_app_url,
            from_bot_menu=False,
        )
        if not init_data:
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.ERROR,
                error="无法获取 Mini App 认证数据 (tgWebAppData)",
            )

        # 1. 使用 initData 换取局部会话 Cookie（绝不污染共享 HTTP 客户端 CookieJar）
        login_resp, login_err = await self._miniapp_request(
            "POST",
            api_base,
            "/api/auth/telegram",
            web_app_url=web_app_url,
            json_body={"initData": init_data},
            retry_on_status=False,
        )
        if login_err == "timeout":
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.TIMEOUT,
                error="Mini App 登录请求超时",
            )
        if login_resp is None:
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.ERROR,
                error=login_err or "Mini App 登录请求失败",
            )

        login_status, login_body, session_cookies = login_resp
        login_msg = _extract_miniapp_message(login_body)
        if login_status in (400, 401, 403, 429):
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.FAILED,
                message=login_msg,
                error=login_msg or f"Mini App 授权失败 (HTTP {login_status})",
            )
        if login_status != 200:
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.ERROR,
                message=truncate_text(str(login_body), 200),
                error=f"Mini App 登录服务端异常 (HTTP {login_status})",
            )
        if not isinstance(login_body, dict) or login_body.get("ok") is not True:
            if login_msg:
                return _ChannelOutcome(
                    channel_label="网页",
                    status=CheckinStatus.FAILED,
                    message=login_msg,
                    error=login_msg,
                )
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(str(login_body), 200),
                error="Mini App 登录返回非预期结构",
            )
        if not session_cookies:
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.ERROR,
                error="Mini App 登录成功但未下发会话 Cookie",
            )

        # 2. 轻量只读查询 /api/user/profile，获取今日网页签到状态、最新余额与到期信息
        prof_resp, prof_err = await self._miniapp_request(
            "GET",
            api_base,
            "/api/user/profile",
            web_app_url=web_app_url,
            cookies=session_cookies,
        )
        if prof_err == "timeout":
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.TIMEOUT,
                error="查询 Mini App 用户档案超时",
            )
        if prof_resp is None:
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.ERROR,
                error=prof_err or "查询 Mini App 用户档案失败",
            )

        prof_status, prof_body, prof_cookies = prof_resp
        session_cookies.update(prof_cookies)
        prof_msg = _extract_miniapp_message(prof_body)
        if prof_status in (400, 401, 403, 429):
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.FAILED,
                message=prof_msg,
                error=prof_msg or f"查询用户档案失败 (HTTP {prof_status})",
            )
        if prof_status != 200:
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.ERROR,
                message=truncate_text(str(prof_body), 200),
                error=f"查询用户档案服务端异常 (HTTP {prof_status})",
            )

        if not isinstance(prof_body, dict) or prof_body.get("ok") is not True:
            if prof_msg:
                return _ChannelOutcome(
                    channel_label="网页",
                    status=CheckinStatus.FAILED,
                    message=prof_msg,
                    error=prof_msg,
                )
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(str(prof_body), 200),
                error="Mini App 用户档案接口返回 ok 非 true",
            )

        profile = _extract_profile_dict(prof_body)
        if profile is None:
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(str(prof_body), 200),
                error="Mini App 用户档案接口返回了无法识别的结构",
            )

        self._miniapp_profile = profile
        profile_score = _safe_int(profile.get("score"))
        if profile.get("checkedInToday") is True:
            self.logger.info("ZZM 网页用户中心今日已签到，当前猫币: %s", profile_score)
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.ALREADY_SIGNED,
                message="今天已经签到过了",
                total_points=profile_score,
            )

        # 3. 执行网页签到（禁止状态码自动重试，避免重复提交）
        self.logger.info("正在提交 ZZM Mini App 网页签到...")
        ck_resp, ck_err = await self._miniapp_request(
            "POST",
            api_base,
            "/api/user/checkin",
            web_app_url=web_app_url,
            cookies=session_cookies,
            json_body={},
            retry_on_status=False,
        )
        if ck_err == "timeout":
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.TIMEOUT,
                error="提交 Mini App 签到请求超时",
            )
        if ck_resp is None:
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.ERROR,
                error=ck_err or "Mini App 签到请求失败",
            )

        ck_status, ck_body, _ = ck_resp
        ck_msg = _extract_miniapp_message(ck_body)
        if ck_status in (400, 401, 403, 429):
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.FAILED,
                message=ck_msg,
                error=ck_msg or f"Mini App 签到被拒绝 (HTTP {ck_status})",
            )
        if ck_status >= 500:
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.ERROR,
                message=truncate_text(str(ck_body), 200),
                error=f"Mini App 签到服务端异常 (HTTP {ck_status})",
            )
        if ck_status != 200 or not isinstance(ck_body, dict):
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(str(ck_body), 200),
                error=f"Mini App 签到返回非预期状态 (HTTP {ck_status})",
            )

        if ck_body.get("ok") is not True:
            if ck_msg:
                return _ChannelOutcome(
                    channel_label="网页",
                    status=CheckinStatus.FAILED,
                    message=ck_msg,
                    error=ck_msg,
                )
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(str(ck_body), 200),
                error="Mini App 签到响应 ok 非 true",
            )

        data = ck_body.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("awardedNow"), bool):
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.UNKNOWN,
                message=truncate_text(str(ck_body), 200),
                error="Mini App 签到响应缺少 awardedNow 状态字段",
            )

        new_score = _safe_int(data.get("newScore"))
        if new_score is None:
            new_score = profile_score

        if data["awardedNow"]:
            reward = _safe_int(data.get("reward"))
            self.logger.info("ZZM 网页签到成功! 获得=%s 猫币, 当前持有=%s 猫币", reward, new_score)
            fallback_msg = f"网页签到成功 (+{reward} 猫币)" if reward is not None else "网页签到成功"
            return _ChannelOutcome(
                channel_label="网页",
                status=CheckinStatus.SUCCESS,
                message=ck_msg or fallback_msg,
                points_earned=reward,
                total_points=new_score,
            )

        self.logger.info("ZZM 网页签到返回今日已签 (awardedNow=false), 当前猫币=%s", new_score)
        return _ChannelOutcome(
            channel_label="网页",
            status=CheckinStatus.ALREADY_SIGNED,
            message=ck_msg or "今天已经签到过了",
            total_points=new_score,
        )

    async def _miniapp_request(
        self,
        method: str,
        api_base: str,
        path: str,
        *,
        web_app_url: str,
        cookies: Optional[dict[str, str]] = None,
        json_body: Optional[dict[str, Any]] = None,
        retry_on_status: bool = True,
    ) -> tuple[Optional[tuple[int, Any, dict[str, str]]], Optional[str]]:
        """发送 Mini App REST 请求，显式通过 Cookie 请求头维持局部会话"""
        url = f"{api_base}{path}"
        headers: dict[str, str] = {
            "Accept": "application/json, text/plain, */*",
            "Origin": api_base,
            "Referer": web_app_url,
            "User-Agent": self.user_agent,
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())

        kwargs: dict[str, Any] = {
            "headers": headers,
            "retry_on_status": retry_on_status,
        }
        if json_body is not None:
            kwargs["json"] = json_body

        try:
            response = await self.http.request(method.upper(), url, **kwargs)
        except httpx.TimeoutException as exc:
            self.logger.warning("ZZM Mini App %s %s 请求超时: %s", method, path, exc)
            return None, "timeout"
        except Exception as exc:
            self.logger.error("ZZM Mini App %s %s 请求异常: %s", method, path, exc)
            return None, f"请求 Mini App 接口异常: {exc}"

        try:
            body: Any = response.json()
        except Exception:
            body = getattr(response, "text", "")

        resp_cookies = _extract_response_cookies(response)
        return (response.status_code, body, resp_cookies), None

    # ==================== 结果聚合与后置补查 ====================

    def _single_outcome_to_result(
        self,
        outcome: _ChannelOutcome,
        *,
        enrich_info: bool,
    ) -> CheckinResult:
        extra = _build_profile_extra_info(self._miniapp_profile, enrich_info=enrich_info)
        return self.make_result(
            outcome.status,
            message=outcome.message,
            points_earned=outcome.points_earned,
            total_points=outcome.total_points,
            extra_info=extra,
            error=outcome.error,
        )

    def _merge_dual_outcomes(
        self,
        bot_outcome: _ChannelOutcome,
        mini_outcome: _ChannelOutcome,
        *,
        enrich_info: bool,
    ) -> CheckinResult:
        """聚合 Bot 面板与 Mini App 网页双通道签到结果，严格暴露任何局部失败"""
        extra: dict[str, str] = {
            "双签": f"{bot_outcome.short_badge()} / {mini_outcome.short_badge()}",
        }
        extra.update(_build_profile_extra_info(self._miniapp_profile, enrich_info=enrich_info))

        # 优先取后执行的网页通道最新总余额，缺失时回退取面板余额
        latest_total = (
            mini_outcome.total_points
            if mini_outcome.total_points is not None
            else bot_outcome.total_points
        )

        # 汇总保留双侧简洁原始文本供日志排查
        msg_parts: list[str] = []
        if bot_outcome.message:
            msg_parts.append(f"[面板] {_first_line_or_compact(bot_outcome.message)}")
        if mini_outcome.message:
            msg_parts.append(f"[网页] {_first_line_or_compact(mini_outcome.message)}")
        combined_message = " | ".join(msg_parts)

        # 情形 1：双通道均达成目标（SUCCESS 或 ALREADY_SIGNED）
        if bot_outcome.is_ok and mini_outcome.is_ok:
            if (
                bot_outcome.status == CheckinStatus.SUCCESS
                or mini_outcome.status == CheckinStatus.SUCCESS
            ):
                earned_values = [
                    item.points_earned
                    for item in (bot_outcome, mini_outcome)
                    if item.status == CheckinStatus.SUCCESS and item.points_earned is not None
                ]
                total_earned = sum(earned_values) if earned_values else None
                return self.success(
                    message=combined_message,
                    points_earned=total_earned,
                    total_points=latest_total,
                    extra_info=extra,
                )
            return self.already_signed(
                message=combined_message or "面板与网页今日均已签到",
                total_points=latest_total,
                extra_info=extra,
            )

        # 情形 2：至少有一条通道失败/超时/异常/未知（绝不静默报成功）
        failures = [item for item in (bot_outcome, mini_outcome) if not item.is_ok]
        primary_failure = failures[0]
        error_parts = [
            f"{item.channel_label}签到{_status_verb(item.status)}: {item.error or item.status.value}"
            for item in failures
        ]
        return self.make_result(
            primary_failure.status,
            message=combined_message,
            total_points=latest_total,
            extra_info=extra,
            error="；".join(error_parts),
        )

    @classmethod
    def _is_myinfo_reply(cls, message: Any) -> bool:
        text = get_message_text(message)
        return any(keyword in text for keyword in cls.info_keywords)

    async def post_checkin_enrich(self, result: CheckinResult) -> CheckinResult:
        """
        补全缺失的当前猫币余额与到期/状态信息：
        - 纯 miniapp 模式下不主动向 Bot 聊天窗发送 /myinfo；
        - 若 Mini App 档案已提供余额与到期时间，零额外成本直接跳过 /myinfo；
        - 仅在缺失 total_points 或开启 enrich_info 但缺失到期信息时，发送一次 /myinfo 补查。
        """
        mode = _parse_mode(self.options.get("mode", "both"))
        if mode == "miniapp":
            return result

        enrich_info = _parse_bool(self.options.get("enrich_info", True), default=True)
        need_balance = result.total_points is None
        need_expire = enrich_info and ("到期" not in result.extra_info) and (self._miniapp_profile is None)

        if not need_balance and not need_expire:
            return result

        info_timeout = min(self.timeout, 10)
        self.logger.debug("正在发送 %s 补查账号猫币余额与到期信息...", self.info_command)
        info_msg = await self.session.send_and_wait_reply(
            self.info_command,
            timeout=info_timeout,
            predicate=self._is_myinfo_reply,
        )
        if info_msg is None:
            self.logger.warning("补查 %s 超时，保留原签到结果", self.info_command)
            return result

        info_text = get_message_text(info_msg)
        if not info_text:
            return result

        if result.total_points is None:
            balance = extract_first_int(info_text, self.info_balance_patterns)
            if balance is not None:
                result.total_points = balance

        if enrich_info:
            if "到期" not in result.extra_info:
                expire_match = re.search(self.info_expire_pattern, info_text)
                if expire_match:
                    result.extra_info["到期"] = expire_match.group(1).strip()

            if "状态" not in result.extra_info:
                status_match = re.search(self.info_status_pattern, info_text)
                if status_match:
                    account_status = status_match.group(1).strip()
                    if account_status and not account_status.startswith("正常"):
                        result.extra_info["状态"] = account_status

        return result


# ==================== 纯函数辅助工具 ====================


def solve_math_expression(text: str) -> Optional[int]:
    """
    安全解析并计算纯文本算术验证码表达式（仅允许整数加减乘除）

    示例：
    - "🧮 签到验证\\n\\n4 + 5 = ?" -> 9
    - "12 × 3 = ？" -> 36
    - "18 ÷ 3 = ?" -> 6
    """
    if not text:
        return None
    matched = _MATH_EXPR_RE.search(text)
    if not matched:
        return None

    expr = matched.group(1)
    normalized = (
        expr.replace("（", "(")
        .replace("）", ")")
        .replace("＋", "+")
        .replace("－", "-")
        .replace("×", "*")
        .replace("x", "*")
        .replace("X", "*")
        .replace("＊", "*")
        .replace("÷", "/")
        .replace("／", "/")
    )

    try:
        tree = ast.parse(normalized, mode="eval")
        value = _eval_safe_math_node(tree.body)
    except Exception:
        return None
    return value


def _eval_safe_math_node(node: ast.AST) -> Optional[int]:
    """受限 AST 整数算术求值，拒绝任意函数调用与非常量节点"""
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return int(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        operand = _eval_safe_math_node(node.operand)
        if operand is None:
            return None
        return operand if isinstance(node.op, ast.UAdd) else -operand
    if isinstance(node, ast.BinOp):
        left = _eval_safe_math_node(node.left)
        right = _eval_safe_math_node(node.right)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.Div):
            if right == 0 or left % right != 0:
                return None
            return left // right
        op_fn = _SAFE_BIN_OPS.get(type(node.op))
        if op_fn is None:
            return None
        return int(op_fn(left, right))
    return None


def _is_math_challenge_message(message: Any) -> bool:
    """判断消息是否为带选项按钮的算术验证题"""
    buttons = get_inline_buttons(message)
    if not buttons:
        return False
    text = get_message_text(message)
    if not text:
        return False
    return solve_math_expression(text) is not None


def _find_answer_button(message: Any, answer: int) -> Optional[Any]:
    """在验证消息内联按钮中精准匹配目标整数答案按钮"""
    target = str(answer)
    buttons = get_inline_buttons(message)

    # 1. 首选严格完全相等匹配（彻底防止 "1" 误匹配到 "10"）
    for btn in buttons:
        if (getattr(btn, "text", "") or "").strip() == target:
            return btn

    # 2. 次选按独立数字 token 匹配（排除前导负号干扰，防止 "-5" 误命中 "5"；仅唯一命中时采用）
    token_pattern = re.compile(rf"(?<![\d-]){re.escape(target)}(?!\d)")
    candidates = [
        btn for btn in buttons if token_pattern.search((getattr(btn, "text", "") or "").strip())
    ]
    if len(candidates) == 1:
        return candidates[0]
    return None


def _extract_web_app_url(message: Any) -> Optional[str]:
    """从面板消息的 web_app 内联按钮提取合法 Mini App URL"""
    for btn in get_inline_buttons(message):
        web_app = getattr(btn, "web_app", None)
        url = getattr(web_app, "url", None) if web_app is not None else None
        if isinstance(url, str):
            cleaned = url.strip().rstrip("/")
            if _is_valid_http_url(cleaned):
                return cleaned
    return None


def _extract_response_cookies(response: Any) -> dict[str, str]:
    """兼容 httpx.Response 与测试 Mock 对象，安全提取非空响应 Cookie 字典"""
    cookies: dict[str, str] = {}
    try:
        raw_cookies = getattr(response, "cookies", None)
    except Exception:
        raw_cookies = None
    if raw_cookies and hasattr(raw_cookies, "items"):
        for k, v in raw_cookies.items():
            key = str(k).strip() if k is not None else ""
            val = str(v).strip() if v is not None else ""
            if key and val:
                cookies[key] = val

    if cookies:
        return cookies

    headers = getattr(response, "headers", None)
    if headers is None:
        return cookies

    set_cookie_values: list[str] = []
    if hasattr(headers, "get_list"):
        set_cookie_values = list(headers.get_list("set-cookie"))
    else:
        raw_header = headers.get("set-cookie") or headers.get("Set-Cookie")
        if isinstance(raw_header, str) and raw_header:
            set_cookie_values = [raw_header]
        elif isinstance(raw_header, list):
            set_cookie_values = [str(item) for item in raw_header]

    for header_val in set_cookie_values:
        if re.search(r";\s*max-age\s*=\s*0(?:\s*;|$)", header_val, re.I):
            continue
        first_pair = header_val.split(";", 1)[0].strip()
        if "=" in first_pair:
            name, value = first_pair.split("=", 1)
            name = name.strip()
            value = value.strip()
            if name and value:
                cookies[name] = value

    return cookies


def _clear_domain_cookies(http_client: Any, api_base: str) -> None:
    """定向清理共享 httpx.AsyncClient 中属于目标域名的 Cookie，防止多账号串号"""
    inner = getattr(http_client, "_client", None)
    jar = getattr(inner, "cookies", None)
    if jar is None:
        return
    host = (urlparse(api_base).hostname or "").lower()
    if not host:
        return

    cookie_jar = getattr(jar, "jar", None)
    if cookie_jar is not None:
        to_remove = []
        for cookie in list(cookie_jar):
            c_domain = (getattr(cookie, "domain", "") or "").lstrip(".").lower()
            if c_domain == host or (c_domain and host.endswith(f".{c_domain}")):
                to_remove.append((cookie.domain, cookie.path, cookie.name))
        for domain, path, name in to_remove:
            try:
                cookie_jar.clear(domain=domain, path=path, name=name)
            except KeyError:
                pass
    elif hasattr(jar, "clear"):
        jar.clear()


def _status_verb(status: CheckinStatus) -> str:
    if status == CheckinStatus.TIMEOUT:
        return "超时"
    if status == CheckinStatus.ERROR:
        return "异常"
    if status == CheckinStatus.UNKNOWN:
        return "状态未知"
    return "失败"


def _extract_profile_dict(payload: Any) -> Optional[dict[str, Any]]:
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    profile = data.get("profile")
    if isinstance(profile, dict):
        return profile
    return None


def _extract_miniapp_message(payload: Any) -> str:
    if isinstance(payload, dict):
        msg = payload.get("message")
        if msg is not None:
            return str(msg).strip()
    return ""


def _build_profile_extra_info(
    profile: Optional[dict[str, Any]],
    *,
    enrich_info: bool,
) -> dict[str, str]:
    """从 Mini App 用户档案提炼脱敏结构化通知字段"""
    if not enrich_info or not isinstance(profile, dict):
        return {}

    extra: dict[str, str] = {}
    is_whitelist = bool(profile.get("isWhitelist"))
    expired = bool(profile.get("expired"))
    expiry_raw = str(profile.get("expiry") or "").strip()

    if is_whitelist:
        extra["到期"] = "白名单(永久)"
    elif expired:
        extra["到期"] = "已过期"
    elif expiry_raw:
        # 统一精简到 YYYY-MM-DD HH:MM 便于推送卡片紧凑展示（兼容空格与 ISO 'T' 分隔）
        match = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})", expiry_raw)
        extra["到期"] = f"{match.group(1)} {match.group(2)}" if match else expiry_raw

    status = str(profile.get("status") or "").strip().lower()
    status_text = str(profile.get("statusText") or "").strip()
    if status and status != "normal":
        extra["状态"] = status_text or status

    return extra


def _parse_mode(value: Any) -> str:
    normalized = str(value or "both").strip().lower()
    if normalized in ("both", "bot", "miniapp"):
        return normalized
    return "both"


def _parse_bool(value: Any, *, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    return default


def _is_valid_http_url(url: str) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _extract_origin(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def _safe_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _first_line_or_compact(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return " / ".join(lines[:3]) if lines else ""
