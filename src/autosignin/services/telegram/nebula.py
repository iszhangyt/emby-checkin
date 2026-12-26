"""
Nebula Emby（星云 / 新版 Nebula Media 管理平台）签到服务

交互模式：Telegram Mini App 认证换 Token + 动作挑战人机验证（MiniAppApiFlow + CaptchaSolver）
机器人：@Nebula_Account_bot
详细流程文档：doc/nebula.md

流程（基于 2026-12-26 新版前后端协议重构）：
1. 通过 RequestWebView（Bot Menu Button，url=https://emby.nebula-media.org/tg）静默获取 initData；
2. 调用 POST /api/v1/telegram/app/session（Body {"init_data": ...}）换取 X-Emby-Token 与 home 快照；
3. 从 home（缺失时按需补查 /api/v1/points/checkin、/api/v1/points、/api/v1/account/membership）读取：
   - checked_in_today == true → 零打码直接返回 ALREADY_SIGNED；
   - enabled == false → 零打码直接返回 FAILED（站点暂未开放签到）；
4. 根据 membership.checkin.guarded 执行签到：
   - guarded == false：直接 POST /api/v1/points/checkin（若返回 action_required 自动转入动作挑战）；
   - guarded == true：POST /api/v1/actions 申请一次性 path、wait_ms 与 challenge（支持 null / turnstile / hcaptcha），
     并发完成人机验证与 wait_ms 等待后再 POST <path> 提交；
5. 精确提取 awarded、balance、streak、next_at 及账号到期/保号/播放状态，缺失余额时容错补查 /api/v1/points
   （补查失败静默降级，绝不覆盖主签到成功状态；Bot 不推送私聊消息，无需标已读）。
"""
import asyncio
from datetime import datetime, timezone
import math
import re
from typing import Any, Optional

import httpx

from ...core.config import CaptchaSolverConfig, ConfigError, NSLSolverConfig
from ...core.matcher import truncate_text
from ...core.registry import register_service
from ...core.result import CheckinResult
from ...core.utils import extract_origin, is_valid_http_url, parse_bool, safe_int
from ...flows.miniapp_api import MiniAppApiFlow
from ...providers.captcha import (
    CaptchaAuthError,
    CaptchaBackendError,
    CaptchaBalanceError,
    CaptchaForbiddenError,
    CaptchaRateLimitError,
    CaptchaSolveError,
    CaptchaSolverError,
    CaptchaTimeoutError,
    create_captcha_solver,
)

# 规范化 ISO 8601 任意位数小数秒（如 Go RFC3339Nano），兼容 Python 3.10+ fromisoformat
_ISO_FRACTION_RE = re.compile(r"(\.\d+)(?=(?:[zZ]|[+-]\d{2}:\d{2})?$)")
# 校验 /api/v1/actions 返回的一次性提交路径，防止异常路径拼装（对齐官方前端正则）
_ACTION_PATH_RE = re.compile(r"^/api/v1/actions/[\w-]{1,64}$")
# 最大 wait_ms 上限（对齐官方前端 Bn = 10000ms）
_MAX_ACTION_WAIT_MS = 10_000
# 503 重试时的默认退避（秒）与最大单次退避上限
_DEFAULT_RETRY_AFTER = 3.0
_MAX_RETRY_AFTER = 15.0

# 对齐新版前端 rr / bt 错误码表，将后端错误码映射为清晰中文提示
_API_ERROR_MESSAGES: dict[str, str] = {
    "already_checked_in": "今天已签到",
    "checkin_disabled": "站点暂未开放签到",
    "challenge_failed": "人机验证未通过，请重试",
    "points_withheld": "积分正在核对，请联系客服",
    "too_many_attempts": "操作太频繁，请稍后再试",
    "too_many_requests": "请求过于频繁，请稍后再试",
    "try_again": "服务端繁忙，请稍后再试",
    "not_found": "动作会话已过期，请重试",
    "session_required": "需要在网页登录后重试",
    "init_data_invalid": "Telegram 授权数据已失效",
    "not_on_this_site": "当前账号归属其他站点",
    "telegram_used": "该 Telegram 账号已绑定其他账户",
    "telegram_blocked": "当前 Telegram 账号受限",
    "action_required": "当前站点要求通过动作验证签到",
}

# 序列化未知响应或日志时必须脱敏的敏感字段名
_SENSITIVE_KEYS = frozenset({
    "token",
    "init_data",
    "initdata",
    "password",
    "secret",
    "id",
    "name",
    "email",
    "username",
    "first_name",
    "login_name_hint",
    "telegram_id",
    "emby_id",
    "device_id",
    "last_ip",
    "ip",
    "addresses",
    "devices",
    "viewings",
    "cdata",
    "site_origin",
})


@register_service("nebula", channel="telegram")
class NebulaHandler(MiniAppApiFlow):
    """Nebula Emby（新版 Nebula Media）签到处理器"""

    points_unit = "积分"
    web_app_url = "https://emby.nebula-media.org/tg"
    api_base = "https://emby.nebula-media.org"
    from_bot_menu = True
    mark_read_on_finish = False

    session_endpoint = "/api/v1/telegram/app/session"
    checkin_endpoint = "/api/v1/points/checkin"
    points_endpoint = "/api/v1/points"
    membership_endpoint = "/api/v1/account/membership"
    actions_endpoint = "/api/v1/actions"

    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        # 允许通过 options 覆盖基址，便于站点迁移域名时免改代码
        custom_web_app = str(self.options.get("web_app_url") or "").strip().rstrip("/")
        has_custom_web_app = is_valid_http_url(custom_web_app)
        if has_custom_web_app:
            self.web_app_url = custom_web_app
            inferred_api_base = extract_origin(custom_web_app)
            if inferred_api_base:
                self.api_base = inferred_api_base

        custom_api_base = str(self.options.get("api_base") or "").strip().rstrip("/")
        if is_valid_http_url(custom_api_base):
            if custom_api_base.endswith("/api/v1"):
                custom_api_base = custom_api_base[: -len("/api/v1")]
            self.api_base = custom_api_base
            if not has_custom_web_app:
                self.web_app_url = f"{custom_api_base}/tg"

        # 若未由引擎注入 captcha_solver（如独立调用或单测），支持从 options.captcha / options.nslsolver 构造
        self._solver_config_error: str = ""
        if self.captcha_solver is None:
            try:
                if "captcha" in self.options and self.options["captcha"] is not None:
                    cap_cfg = CaptchaSolverConfig().merge_override(self.options["captcha"])
                    self.captcha_solver = create_captcha_solver(cap_cfg, http_client=self.http)
                elif "nslsolver" in self.options and self.options["nslsolver"] is not None:
                    nsl_cfg = NSLSolverConfig().merge_override(self.options["nslsolver"])
                    self.captcha_solver = create_captcha_solver(
                        nsl_cfg.to_captcha_config(), http_client=self.http
                    )
                self.nslsolver = self.captcha_solver
            except ConfigError as exc:
                self._solver_config_error = str(exc)

        self._active_user_agent: str = self.user_agent

    def _clean_web_app_url(self) -> str:
        """返回剥离 #fragment 与查询串后的规范 Mini App URL"""
        return self.web_app_url.split("#", 1)[0].split("?", 1)[0]

    def _build_headers(
        self,
        token: Optional[str] = None,
        *,
        is_json: bool = False,
    ) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": self._active_user_agent,
        }
        if token:
            headers["X-Emby-Token"] = token
        if is_json:
            headers["Content-Type"] = "application/json"
        return headers

    async def checkin_with_init_data(self, init_data: str) -> CheckinResult:
        # 每次运行重置活跃 UA，并隔离目标域名的 Cookie（官方前端亦使用 credentials: "omit"）
        self._active_user_agent = self.user_agent
        self.http.clear_domain_cookies(self.api_base)
        try:
            return await self._run_checkin_flow(init_data)
        finally:
            self.http.clear_domain_cookies(self.api_base)

    async def _run_checkin_flow(self, init_data: str) -> CheckinResult:
        enrich_info = parse_bool(self.options.get("enrich_info", True), default=True)

        # 1. 使用 initData 换取会话 X-Emby-Token 与首页聚合快照
        self.logger.info("正在建立 Nebula Mini App 会话...")
        session_data, session_err = await self._create_session(init_data)
        if session_data is None:
            return session_err or self.error("无法建立 Nebula 会话")

        token = session_data["token"]
        home = session_data.get("home") if isinstance(session_data.get("home"), dict) else {}

        # 2. 提取或补查签到状态、积分余额与会员信息
        checkin_info = home.get("checkin") if isinstance(home.get("checkin"), dict) else None
        if checkin_info is None:
            checkin_info, ck_err = await self._fetch_checkin_status(token)
            if checkin_info is None:
                return ck_err or self.error("无法获取 Nebula 签到状态")

        points_info = home.get("points") if isinstance(home.get("points"), dict) else None
        membership_info = home.get("membership") if isinstance(home.get("membership"), dict) else None
        playback_info = home.get("playback") if isinstance(home.get("playback"), dict) else None

        if membership_info is None:
            membership_info = await self._try_fetch_json(token, self.membership_endpoint)
        if points_info is None:
            points_info = await self._try_fetch_json(token, self.points_endpoint)

        current_balance = _extract_available_points(points_info)

        # 3. 预检：今日已签到或未开放签到时零打码直接返回
        if checkin_info.get("checked_in_today") is True:
            extra = _build_extra_info(
                streak=safe_int(checkin_info.get("streak")),
                next_at=checkin_info.get("next_at"),
                membership=membership_info,
                playback=playback_info,
                enrich_info=enrich_info,
            )
            next_text = extra.get("下次签到")
            msg = f"今日已签到，下次签到时间: {next_text}" if next_text else "今日已签到"
            self.logger.info("Nebula 今日已签到，当前积分: %s", current_balance)
            return self.already_signed(message=msg, total_points=current_balance, extra_info=extra)

        if checkin_info.get("enabled") is False:
            self.logger.warning("Nebula 当前未开放签到 (checkin.enabled=false)")
            return self.failed(message="站点暂未开放签到", error="站点暂未开放签到")

        # 4. 按 membership.checkin.guarded 决定走受控动作还是直签
        is_guarded = _is_checkin_guarded(membership_info)
        if is_guarded:
            submit_resp, submit_err = await self._submit_guarded_checkin(token)
        else:
            submit_resp, submit_err = await self._submit_direct_checkin(token)
            if submit_resp is not None and submit_resp[0] != 200:
                code, _ = _extract_error_code_and_text(submit_resp[1])
                if code == "action_required":
                    self.logger.info("Nebula 服务端要求动作验证 (action_required)，自动切换受控签到流程...")
                    submit_resp, submit_err = await self._submit_guarded_checkin(token)

        if submit_err is not None:
            return submit_err
        if submit_resp is None:
            return self.error("Nebula 签到提交未返回有效结果")

        status_code, payload, retry_after = submit_resp

        # 5. 判定签到提交结果
        if status_code == 200 and isinstance(payload, dict):
            awarded = safe_int(payload.get("awarded"))
            if awarded is None or awarded < 0:
                return self.unknown(
                    _sanitize_payload_snippet(payload),
                    reason="Nebula 签到成功响应缺少合法奖励积分字段 (awarded)",
                )

            final_balance = safe_int(payload.get("balance"))
            if final_balance is None or final_balance < 0:
                refreshed_pts = await self._try_fetch_json(token, self.points_endpoint)
                final_balance = _extract_available_points(refreshed_pts)

            extra = _build_extra_info(
                streak=safe_int(payload.get("streak")),
                next_at=payload.get("next_at"),
                membership=membership_info,
                playback=playback_info,
                enrich_info=enrich_info,
            )
            self.logger.info("Nebula 签到成功! 获得 +%d 积分，当前积分: %s", awarded, final_balance)
            return self.success(
                message=f"签到成功 (+{awarded} {self.points_unit})",
                points_earned=awarded,
                total_points=final_balance,
                extra_info=extra,
            )

        err_code, err_text = _extract_error_code_and_text(payload)
        if err_code == "already_checked_in":
            return await self._build_already_signed_from_recheck(
                token,
                fallback_balance=current_balance,
                membership=membership_info,
                playback=playback_info,
                enrich_info=enrich_info,
            )

        # 非明确业务失败时（如 409/500/并发重复提交）二次核验 /api/v1/points/checkin，防止误报
        if status_code in (409, 500) or err_code in ("try_again", "not_found"):
            rechecked = await self._try_fetch_json(token, self.checkin_endpoint)
            if isinstance(rechecked, dict) and rechecked.get("checked_in_today") is True:
                return await self._build_already_signed_from_recheck(
                    token,
                    rechecked_checkin=rechecked,
                    fallback_balance=current_balance,
                    membership=membership_info,
                    playback=playback_info,
                    enrich_info=enrich_info,
                )

        if status_code == 429 or err_code in ("too_many_requests", "too_many_attempts"):
            suffix = f"（约 {int(retry_after)} 秒后重试）" if retry_after else ""
            msg = f"操作过于频繁，请稍后再试{suffix}"
            return self.failed(message=msg, error=f"Nebula 触发频率限制 (HTTP {status_code})")

        if status_code == 401:
            detail = _format_friendly_error(err_code, err_text) or "会话令牌已失效"
            return self.failed(message=detail, error=f"Nebula 认证失效: {detail}")

        friendly = _format_friendly_error(err_code, err_text)
        if friendly:
            return self.failed(message=friendly, error=friendly)

        if status_code >= 500:
            return self.error(
                f"Nebula 签到服务端异常: HTTP {status_code}",
                message=_sanitize_payload_snippet(payload),
            )

        return self.unknown(
            _sanitize_payload_snippet(payload),
            reason=f"Nebula 签到接口返回无法识别的响应 (HTTP {status_code})",
        )

    async def _create_session(
        self,
        init_data: str,
    ) -> tuple[Optional[dict[str, Any]], Optional[CheckinResult]]:
        """调用 POST /api/v1/telegram/app/session 换取 X-Emby-Token 与首页快照"""
        resp, err_kind = await self._api_request(
            "POST",
            self.session_endpoint,
            token=None,
            json_body={"init_data": init_data},
            retry_on_status=True,
        )
        if err_kind == "timeout":
            return None, self.timeout_result("建立 Nebula Mini App 会话超时")
        if resp is None:
            return None, self.error(err_kind or "建立 Nebula Mini App 会话失败")

        status_code, payload, retry_after = resp
        if status_code == 429:
            suffix = f"（约 {int(retry_after)} 秒后重试）" if retry_after else ""
            return None, self.failed(
                message=f"请求过于频繁，请稍后再试{suffix}",
                error="建立会话触发频率限制 (HTTP 429)",
            )

        err_code, err_text = _extract_error_code_and_text(payload)
        if status_code != 200:
            if status_code in (400, 401, 403, 404, 409):
                detail = _format_friendly_error(err_code, err_text) or f"HTTP {status_code}"
                return None, self.failed(message=detail, error=f"Nebula 会话校验失败: {detail}")
            return None, self.error(
                f"建立 Nebula 会话失败: HTTP {status_code}",
                message=_sanitize_payload_snippet(payload),
            )

        if not isinstance(payload, dict) or not isinstance(payload.get("linked"), bool):
            return None, self.unknown(
                _sanitize_payload_snippet(payload),
                reason="Nebula 会话响应格式异常（缺少 linked 布尔字段）",
            )

        if payload["linked"] is False:
            return None, self.failed(
                message="当前 Telegram 账号尚未绑定 Nebula 账号",
                error="Telegram 账号未绑定 Nebula 账号 (linked=false)",
            )

        token = str(payload.get("token") or "").strip()
        if not token:
            if str(payload.get("site_id") or "").strip():
                return None, self.failed(
                    message="当前账号归属其他站点",
                    error="Nebula 账号归属其他站点（未下发当前站点 token）",
                )
            return None, self.unknown(
                _sanitize_payload_snippet(payload),
                reason="Nebula 会话响应缺少有效 token",
            )

        return {**payload, "token": token}, None

    async def _fetch_checkin_status(
        self,
        token: str,
    ) -> tuple[Optional[dict[str, Any]], Optional[CheckinResult]]:
        """补查 GET /api/v1/points/checkin"""
        resp, err_kind = await self._api_request(
            "GET",
            self.checkin_endpoint,
            token=token,
            retry_on_status=True,
        )
        if err_kind == "timeout":
            return None, self.timeout_result("查询 Nebula 签到状态超时")
        if resp is None:
            return None, self.error(err_kind or "获取 Nebula 签到状态失败")

        status_code, payload, _ = resp
        if status_code == 429:
            return None, self.failed(message="请求过于频繁，请稍后再试", error="查询签到状态触发限流 (HTTP 429)")
        if status_code in (400, 401, 403):
            err_code, err_text = _extract_error_code_and_text(payload)
            detail = _format_friendly_error(err_code, err_text) or f"HTTP {status_code}"
            return None, self.failed(message=detail, error=f"查询 Nebula 签到状态被拒: {detail}")
        if status_code != 200:
            return None, self.error(
                f"获取 Nebula 签到状态失败: HTTP {status_code}",
                message=_sanitize_payload_snippet(payload),
            )
        if not isinstance(payload, dict) or not isinstance(payload.get("enabled"), bool):
            return None, self.unknown(
                _sanitize_payload_snippet(payload),
                reason="Nebula 签到状态响应缺少 enabled 字段",
            )
        return payload, None

    async def _submit_direct_checkin(
        self,
        token: str,
    ) -> tuple[Optional[tuple[int, Any, Optional[float]]], Optional[CheckinResult]]:
        """非受控模式直接调用 POST /api/v1/points/checkin（禁止底层重试防止重复提交）"""
        self.logger.info("正在提交 Nebula 每日签到（直签模式）...")
        resp, err_kind = await self._api_request(
            "POST",
            self.checkin_endpoint,
            token=token,
            retry_on_status=False,
            retry_on_error=False,
        )
        if err_kind == "timeout":
            return None, self.timeout_result("提交 Nebula 签到请求超时")
        if resp is None:
            return None, self.error(err_kind or "提交 Nebula 签到请求失败")
        return resp, None

    async def _submit_guarded_checkin(
        self,
        token: str,
    ) -> tuple[Optional[tuple[int, Any, Optional[float]]], Optional[CheckinResult]]:
        """
        受控动作模式签到：
        1. POST /api/v1/actions 申请一次性提交路径、wait_ms 与 challenge；
        2. 并发执行人机验证求解（null / turnstile / hcaptcha）与 wait_ms 最小等待；
        3. POST <path> 提交 {"challenge": token}；遇 challenge_failed 最多按配置重试。
        """
        raw_retries = safe_int(self.options.get("max_challenge_retries"))
        max_challenge_retries = max(0, raw_retries) if raw_retries is not None else 1

        for attempt in range(max_challenge_retries + 1):
            action_data, passthrough_resp, action_err = await self._create_checkin_action(token)
            if action_err is not None:
                return None, action_err
            if passthrough_resp is not None:
                return passthrough_resp, None
            assert action_data is not None

            action_path: str = action_data["path"]
            wait_ms: int = action_data["wait_ms"]
            challenge: Optional[dict[str, str]] = action_data["challenge"]

            challenge_token, challenge_err = await self._resolve_action_challenge(challenge, wait_ms)
            if challenge_err is not None:
                return None, challenge_err

            self.logger.info("正在提交 Nebula 受控签到动作...")
            submit_resp, submit_err = await self._post_action_with_503_retry(
                token,
                action_path,
                challenge_token or "",
            )
            if submit_err is not None:
                return None, submit_err
            assert submit_resp is not None

            status_code, payload, _ = submit_resp
            if status_code != 200 and challenge is not None and attempt < max_challenge_retries:
                err_code, _ = _extract_error_code_and_text(payload)
                if err_code == "challenge_failed":
                    self.logger.warning(
                        "Nebula 人机验证校验未通过 (challenge_failed)，重新申请动作重试 (%d/%d)...",
                        attempt + 1,
                        max_challenge_retries,
                    )
                    continue

            return submit_resp, None

        return None, self.failed(message="人机验证多次未通过", error="Nebula 人机验证超过最大重试次数")

    async def _create_checkin_action(
        self,
        token: str,
    ) -> tuple[
        Optional[dict[str, Any]],
        Optional[tuple[int, Any, Optional[float]]],
        Optional[CheckinResult],
    ]:
        """调用 POST /api/v1/actions 申请 checkin 动作会话（支持 503 短退避，禁止底层静默重试）"""
        self.logger.info("正在向 Nebula 申请签到动作验证会话...")
        for attempt in range(3):
            resp, err_kind = await self._api_request(
                "POST",
                self.actions_endpoint,
                token=token,
                json_body={"action": "checkin", "ref": ""},
                retry_on_status=False,
                retry_on_error=False,
            )
            if err_kind == "timeout":
                return None, None, self.timeout_result("申请 Nebula 签到动作会话超时")
            if resp is None:
                return None, None, self.error(err_kind or "申请 Nebula 签到动作会话失败")

            status_code, payload, retry_after = resp
            if status_code == 503 and attempt < 2:
                delay = min(_MAX_RETRY_AFTER, retry_after or _DEFAULT_RETRY_AFTER)
                self.logger.warning("Nebula /api/v1/actions 返回 503，%.1fs 后重试...", delay)
                await asyncio.sleep(delay)
                continue

            if status_code == 429:
                suffix = f"（约 {int(retry_after)} 秒后重试）" if retry_after else ""
                return None, None, self.failed(
                    message=f"请求过于频繁，请稍后再试{suffix}",
                    error="申请签到动作触发频率限制 (HTTP 429)",
                )

            if status_code != 200:
                err_code, err_text = _extract_error_code_and_text(payload)
                if err_code == "already_checked_in":
                    # 透传给主流程统一处理，保留已获取的余额、会员到期与播放状态上下文
                    return None, resp, None
                friendly = _format_friendly_error(err_code, err_text)
                if friendly:
                    return None, None, self.failed(message=friendly, error=friendly)
                if status_code >= 500:
                    return None, None, self.error(
                        f"申请 Nebula 签到动作失败: HTTP {status_code}",
                        message=_sanitize_payload_snippet(payload),
                    )
                return None, None, self.unknown(
                    _sanitize_payload_snippet(payload),
                    reason=f"申请 Nebula 签到动作返回无法识别的响应 (HTTP {status_code})",
                )

            if not isinstance(payload, dict):
                return None, None, self.unknown(
                    _sanitize_payload_snippet(payload),
                    reason="Nebula 动作会话响应非 JSON 对象",
                )

            path = str(payload.get("path") or "").strip()
            if not _ACTION_PATH_RE.match(path):
                return None, None, self.unknown(
                    _sanitize_payload_snippet(payload),
                    reason="Nebula 动作会话返回的提交路径格式无效",
                )

            raw_wait = safe_int(payload.get("wait_ms"))
            wait_ms = min(_MAX_ACTION_WAIT_MS, max(0, raw_wait or 0))

            raw_ch = payload.get("challenge")
            challenge: Optional[dict[str, str]] = None
            if isinstance(raw_ch, dict):
                provider = str(raw_ch.get("provider") or "turnstile").strip().lower()
                site_key = str(raw_ch.get("site_key") or "").strip()
                challenge = {
                    "provider": provider,
                    "site_key": site_key,
                    "action": str(raw_ch.get("action") or "").strip(),
                    "cdata": str(raw_ch.get("cdata") or "").strip(),
                }

            return {"path": path, "wait_ms": wait_ms, "challenge": challenge}, None, None

        return None, None, self.error("申请 Nebula 签到动作失败：服务端持续不可用 (HTTP 503)")

    async def _post_action_with_503_retry(
        self,
        token: str,
        action_path: str,
        challenge_token: str,
    ) -> tuple[Optional[tuple[int, Any, Optional[float]]], Optional[CheckinResult]]:
        """提交 POST /api/v1/actions/{id}（仅对 503 按 Retry-After 短退避，禁止底层网络错误重试）"""
        for attempt in range(3):
            resp, err_kind = await self._api_request(
                "POST",
                action_path,
                token=token,
                json_body={"challenge": challenge_token},
                retry_on_status=False,
                retry_on_error=False,
            )
            if err_kind == "timeout":
                return None, self.timeout_result("提交 Nebula 签到动作超时")
            if resp is None:
                return None, self.error(err_kind or "提交 Nebula 签到动作失败")

            status_code, _, retry_after = resp
            if status_code == 503 and attempt < 2:
                delay = min(_MAX_RETRY_AFTER, retry_after or _DEFAULT_RETRY_AFTER)
                self.logger.warning("Nebula 提交签到动作返回 503，%.1fs 后重试...", delay)
                await asyncio.sleep(delay)
                continue
            return resp, None

        return None, self.error("提交 Nebula 签到动作失败：服务端持续不可用 (HTTP 503)")

    async def _resolve_action_challenge(
        self,
        challenge: Optional[dict[str, str]],
        wait_ms: int,
    ) -> tuple[Optional[str], Optional[CheckinResult]]:
        """并发求解动作挑战（null / turnstile / hcaptcha）并确保满足服务端 wait_ms 延迟要求"""
        wait_sec = wait_ms / 1000.0

        if challenge is None:
            if wait_sec > 0:
                self.logger.info("Nebula 动作无需人机验证，等待 %.2fs 后提交...", wait_sec)
                await asyncio.sleep(wait_sec)
            return "", None

        provider = challenge["provider"]
        site_key = challenge["site_key"]
        if not site_key:
            return None, self.error(f"Nebula 动作挑战 ({provider}) 缺少 site_key")

        if self._solver_config_error:
            self.logger.error("%s", self._solver_config_error)
            return None, self.error(self._solver_config_error)

        if self.captcha_solver is None:
            reason = (
                f"Nebula 新版签到启用了 {provider} 人机验证，"
                "请在顶层 captcha（provider/api_key）或服务 options.captcha 中配置支持该类型的打码服务"
            )
            self.logger.warning("%s", reason)
            return None, self.failed(message=reason, error=reason)

        if provider not in ("turnstile", "hcaptcha"):
            return None, self.failed(
                message=f"暂不支持的人机验证类型: {provider}",
                error=f"Nebula 动作挑战返回了未支持的验证类型: {provider}",
            )

        if provider == "hcaptcha" and not self.captcha_solver.supports_hcaptcha:
            reason = (
                f"当前配置的打码服务 ({self.captcha_solver.provider_name}) 不支持 hCaptcha，"
                "请在 captcha 或 options.captcha 中配置支持 hCaptcha 的打码商"
            )
            self.logger.warning("%s", reason)
            return None, self.failed(message=reason, error=reason)

        solver_name = self.captcha_solver.provider_name
        self.logger.info("正在通过 %s 求解 Nebula %s 人机验证...", solver_name, provider)

        async def _solve() -> str:
            assert self.captcha_solver is not None
            clean_url = self._clean_web_app_url()
            if provider == "turnstile":
                sol = await self.captcha_solver.solve_turnstile(
                    site_key=site_key,
                    url=clean_url,
                    action=challenge.get("action") or None,
                    cdata=challenge.get("cdata") or None,
                )
            else:
                sol = await self.captcha_solver.solve_hcaptcha(
                    site_key=site_key,
                    url=clean_url,
                )
            if sol.user_agent:
                self._active_user_agent = sol.user_agent
            return sol.token

        async def _wait_floor() -> None:
            if wait_sec > 0:
                await asyncio.sleep(wait_sec)

        try:
            # 并发执行打码与 wait_ms 最小等待；异常或协程取消时回收所有子任务避免泄漏
            solve_task = asyncio.create_task(_solve())
            wait_task = asyncio.create_task(_wait_floor())
            try:
                solved_token = await solve_task
                await wait_task
                return solved_token, None
            except BaseException:
                for task in (solve_task, wait_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(solve_task, wait_task, return_exceptions=True)
                raise
        except CaptchaTimeoutError as exc:
            return None, self.timeout_result(str(exc))
        except CaptchaAuthError as exc:
            return None, self.error(f"{solver_name} API Key 无效: {exc}")
        except CaptchaBalanceError as exc:
            return None, self.error(f"{solver_name} 账户余额不足: {exc}")
        except CaptchaForbiddenError as exc:
            return None, self.failed(
                message=f"{solver_name} 不支持或无权求解 {provider}: {exc}",
                error=f"{solver_name} 无权使用 {provider}: {exc}",
            )
        except CaptchaRateLimitError as exc:
            return None, self.failed(
                message=f"{solver_name} 触发频率限制或队列已满，请稍后重试",
                error=f"{solver_name} 触发频率限制或队列已满: {exc}",
            )
        except (CaptchaSolveError, CaptchaBackendError) as exc:
            return None, self.failed(
                message=f"{provider} 求解失败: {exc}",
                error=f"{solver_name} 求解 {provider} 失败: {exc}",
            )
        except CaptchaSolverError as exc:
            return None, self.error(f"调用 {solver_name} 异常: {exc}")

    async def _build_already_signed_from_recheck(
        self,
        token: str,
        *,
        rechecked_checkin: Optional[dict[str, Any]] = None,
        fallback_balance: Optional[int],
        membership: Optional[dict[str, Any]],
        playback: Optional[dict[str, Any]],
        enrich_info: bool,
    ) -> CheckinResult:
        """统一构建重复签到结果，按需低成本刷新积分与签到元数据（异常静默降级）"""
        ck = rechecked_checkin or await self._try_fetch_json(token, self.checkin_endpoint)
        pts = await self._try_fetch_json(token, self.points_endpoint)
        balance = _extract_available_points(pts)
        if balance is None:
            balance = fallback_balance

        extra = _build_extra_info(
            streak=safe_int(ck.get("streak")) if isinstance(ck, dict) else None,
            next_at=ck.get("next_at") if isinstance(ck, dict) else None,
            membership=membership,
            playback=playback,
            enrich_info=enrich_info,
        )
        next_text = extra.get("下次签到")
        msg = f"今日已签到，下次签到时间: {next_text}" if next_text else "今日已签到"
        return self.already_signed(message=msg, total_points=balance, extra_info=extra)

    async def _try_fetch_json(self, token: str, endpoint: str) -> Optional[dict[str, Any]]:
        """容错只读 GET 查询（单次不重试，任何异常或非 200 均静默降级返回 None）"""
        try:
            resp, err_kind = await self._api_request(
                "GET",
                endpoint,
                token=token,
                retry_on_status=False,
            )
            if err_kind or resp is None:
                return None
            status_code, payload, _ = resp
            if status_code == 200 and isinstance(payload, dict):
                return payload
        except Exception as exc:
            self.logger.warning("容错查询 Nebula %s 异常（已静默降级）: %s", endpoint, exc)
        return None

    async def _api_request(
        self,
        method: str,
        endpoint: str,
        *,
        token: Optional[str],
        json_body: Optional[dict[str, Any]] = None,
        retry_on_status: bool = True,
        retry_on_error: bool = True,
    ) -> tuple[Optional[tuple[int, Any, Optional[float]]], Optional[str]]:
        """统一执行 HTTP 请求并区分超时与其他网络异常"""
        url = f"{self.api_base}{endpoint}"
        headers = self._build_headers(token, is_json=(json_body is not None))
        kwargs: dict[str, Any] = {
            "headers": headers,
            "retry_on_status": retry_on_status,
            "retry_on_error": retry_on_error,
        }
        if json_body is not None:
            kwargs["json"] = json_body

        try:
            response = await self.http.request(method.upper(), url, **kwargs)
        except httpx.TimeoutException as exc:
            self.logger.warning("Nebula %s %s 请求超时: %s", method, endpoint, exc)
            return None, "timeout"
        except Exception as exc:
            self.logger.error("Nebula %s %s 请求异常: %s", method, endpoint, exc)
            return None, f"请求 Nebula 接口异常: {exc}"

        retry_after = _parse_retry_after(response.headers.get("Retry-After"))
        try:
            body: Any = response.json()
        except Exception:
            body = response.text
        return (response.status_code, body, retry_after), None


def _is_checkin_guarded(membership: Optional[dict[str, Any]]) -> bool:
    """对齐官方前端：读取 membership.checkin.guarded"""
    if not isinstance(membership, dict):
        return False
    ck = membership.get("checkin")
    if isinstance(ck, dict):
        return ck.get("guarded") is True
    return False


def _extract_available_points(points: Optional[dict[str, Any]]) -> Optional[int]:
    """对齐官方前端：可用积分 = max(0, balance - reserved)"""
    if not isinstance(points, dict):
        return None
    balance = safe_int(points.get("balance"))
    if balance is None:
        return None
    reserved = safe_int(points.get("reserved")) or 0
    return max(0, balance - max(0, reserved))


def _extract_error_code_and_text(payload: Any) -> tuple[str, str]:
    """兼容新版前端 Bt 解析器：同时读取 code/Code 与 error/Error/message"""
    if not isinstance(payload, dict):
        return "", ""
    raw_code = payload.get("code") or payload.get("Code") or ""
    raw_err = payload.get("error") or payload.get("Error") or payload.get("message") or ""
    code = str(raw_code).strip().lower() if isinstance(raw_code, str) else ""
    text = str(raw_err).strip() if isinstance(raw_err, str) else ""
    return code, text


def _format_friendly_error(err_code: str, err_text: str) -> str:
    if err_code and err_code in _API_ERROR_MESSAGES:
        return _API_ERROR_MESSAGES[err_code]
    cleaned = err_text.strip()
    if cleaned and cleaned.lower() not in ("ok", "success"):
        return cleaned
    return ""


def _parse_retry_after(raw: Optional[str]) -> Optional[float]:
    if not raw:
        return None
    try:
        val = float(raw.strip())
        return val if (math.isfinite(val) and val > 0) else None
    except ValueError:
        return None


def _redact_sensitive(obj: Any) -> Any:
    """递归脱敏响应体中的令牌、凭据、设备与观影历史"""
    if isinstance(obj, dict):
        return {
            key: "***" if str(key).lower() in _SENSITIVE_KEYS else _redact_sensitive(val)
            for key, val in obj.items()
        }
    if isinstance(obj, list):
        return [_redact_sensitive(item) for item in obj]
    return obj


def _sanitize_payload_snippet(payload: Any, max_len: int = 200) -> str:
    return truncate_text(str(_redact_sensitive(payload)), max_len)


def _parse_utc_datetime(raw: Any) -> Optional[datetime]:
    """解析服务端 ISO 8601 / RFC3339Nano UTC 时间字符串，兼容 Python 3.10+"""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None

    normalized = _ISO_FRACTION_RE.sub(
        lambda m: f".{m.group(1)[1:7].ljust(6, '0')}",
        text,
        count=1,
    )
    iso_candidate = f"{normalized[:-1]}+00:00" if normalized.endswith(("Z", "z")) else normalized
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc)
        return dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _format_local_datetime(raw: Any) -> str:
    """将 UTC 时间字符串转为当前运行环境本地时间（YYYY-MM-DD HH:MM）"""
    dt = _parse_utc_datetime(raw)
    if dt is not None:
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    return str(raw).strip() if raw else ""


def _build_extra_info(
    *,
    streak: Optional[int],
    next_at: Any,
    membership: Optional[dict[str, Any]],
    playback: Optional[dict[str, Any]],
    enrich_info: bool,
    now_utc: Optional[datetime] = None,
) -> dict[str, str]:
    """从新版 Nebula 快照提炼脱敏后的结构化通知字段"""
    extra: dict[str, str] = {}
    current = now_utc or datetime.now(timezone.utc)

    if streak is not None and streak > 0:
        extra["连续签到"] = f"{streak} 天"

    next_formatted = _format_local_datetime(next_at)
    if next_formatted:
        extra["下次签到"] = next_formatted

    if not enrich_info:
        return extra

    if isinstance(membership, dict):
        kind = str(membership.get("kind") or "").strip().lower()
        expire_raw = membership.get("expires_at")
        if kind == "whitelist" and not expire_raw:
            extra["到期"] = "永久有效"
        elif expire_raw:
            expire_dt = _parse_utc_datetime(expire_raw)
            if expire_dt is not None and expire_dt <= current:
                extra["到期"] = "已过期"
            else:
                extra["到期"] = _format_local_datetime(expire_raw)
        elif kind == "none":
            extra["Emby"] = "尚未启用"

        keepalive = membership.get("keepalive")
        if isinstance(keepalive, dict) and keepalive.get("applies") is True and kind != "whitelist":
            state = str(keepalive.get("state") or "ok").strip().lower()
            if state == "warning":
                dl = _format_local_datetime(keepalive.get("deadline"))
                extra["保号"] = f"即将过期({dl})" if dl else "保号预警"
            elif state == "suspended":
                can_restore = keepalive.get("can_restore") is True
                extra["保号"] = "已停用(可恢复)" if can_restore else "已停用"

    if isinstance(playback, dict) and playback.get("can_play") is False:
        code = str(playback.get("code") or "").strip()
        extra["状态"] = f"播放受限({code})" if (code and code != "ok") else "播放受限"

    return extra
