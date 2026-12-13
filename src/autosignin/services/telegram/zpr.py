"""
纸片人 Emby（纸片人传送门）签到服务

交互模式：Web API 签到型（双认证通道：优先 /checkin 链接令牌登录以贴合手动流程，失败自动降级 Mini App 登录）
机器人：@zpr_emby_bot
详细流程文档：doc/zpr.md

流程：
1. 获取网页控制台 Bearer JWT（支持 options.auth_mode: auto | bind | tma，默认 auto）：
   - 主通道（与手动操作一致）：向机器人发送 /checkin，从回复按钮 URL 解析一次性 token，调用 POST /api/v1/auth/telegram-bind；
   - 降级通道：当 /checkin 获取失败时，通过 RequestWebView 获取 tgWebAppData，调用 POST /api/v1/auth/telegram-tma-login；
2. 调用 GET /api/v1/economy/check-in/status 预查今日打卡状态；
3. 未签到则调用 POST /api/v1/economy/check-in 执行打卡（禁用状态码自动重试，防止重复提交）；
4. 后置只读补查（post_checkin_enrich）：
   - 补全纸币余额、活力值（核心保号指标）、连续签到天数与 Emby 账号状态（未开通/异常告警）；
   - 任何只读补查异常均静默降级，绝不影响主签到成功状态。
"""
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

import httpx

from ...clients.telegram import get_inline_buttons
from ...core.registry import register_service
from ...core.result import CheckinResult
from ...flows.base import BaseTelegramHandler

# 官方错误码到中文提示映射（来源：前端控制台错误码表）
ZPR_ERROR_MESSAGES: dict[str, str] = {
    "AUTH_REQUIRED": "请先登录后再进行操作",
    "AUTH_INVALID_TOKEN": "登录凭证无效或已失效",
    "AUTH_FORBIDDEN": "无权访问此功能",
    "USER_NOT_FOUND": "用户不存在",
    "USER_BANNED": "账号已被封禁",
    "USER_FROZEN": "账号已被管理员冻结",
    "WEB_NOT_ACTIVATED": "Web 访问尚未激活，请先在网页端完成激活",
    "ALREADY_CHECKED_IN": "今日已完成打卡",
    "ACCOUNT_ARCHIVED": "账号当前处于封存状态",
    "RATE_LIMIT_EXCEEDED": "操作过于频繁，请稍后再试",
    "SYSTEM_ERROR": "服务端系统异常，请稍后重试",
}

DEFAULT_AP_MAX = 14
AUTH_TIMEOUT_CODE = "__TIMEOUT__"
FATAL_AUTH_ERROR_CODES = frozenset({
    "USER_BANNED",
    "USER_FROZEN",
    "WEB_NOT_ACTIVATED",
    "AUTH_FORBIDDEN",
})


@register_service("zpr", channel="telegram")
class ZprHandler(BaseTelegramHandler):
    """纸片人 Emby 签到处理器"""

    points_unit = "纸币"
    site_origin = "https://zpr-emby-bot.9521732.xyz"
    web_app_url = "https://zpr-emby-bot.9521732.xyz/dashboard"
    api_base = "https://zpr-emby-bot.9521732.xyz/api/v1"
    checkin_command = "/checkin"
    ap_max = DEFAULT_AP_MAX
    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._jwt_token: Optional[str] = None
        self._latest_ap_balance: Optional[int] = None

        custom_api_base = str(self.options.get("api_base") or "").strip().rstrip("/")
        if custom_api_base:
            parsed = urlparse(custom_api_base)
            if parsed.scheme in ("http", "https") and parsed.netloc:
                self.api_base = custom_api_base
                self.site_origin = f"{parsed.scheme}://{parsed.netloc}"
                self.web_app_url = f"{self.site_origin}/dashboard"

    async def run(self) -> CheckinResult:
        """执行完整生命周期并在结束后清理内存中的临时凭证"""
        self._jwt_token = None
        self._latest_ap_balance = None
        try:
            return await super().run()
        finally:
            self._jwt_token = None
            self._latest_ap_balance = None

    def _build_headers(
        self,
        token: Optional[str] = None,
        *,
        referer: Optional[str] = None,
        has_json_body: bool = False,
    ) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Origin": self.site_origin,
            "Referer": referer or self.web_app_url,
            "User-Agent": self.user_agent,
        }
        if has_json_body:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def checkin(self) -> CheckinResult:
        # 1. 双通道认证换取 Bearer JWT
        token, auth_err_code, auth_err_msg = await self._authenticate()
        if not token:
            if auth_err_code == AUTH_TIMEOUT_CODE:
                return self.timeout_result(auth_err_msg or "纸片人登录认证超时")
            if auth_err_code in FATAL_AUTH_ERROR_CODES:
                return self.failed(message=auth_err_msg, error=auth_err_msg)
            return self.error(auth_err_msg or "无法获取纸片人网页端登录凭证")

        self._jwt_token = token

        # 2. 预查今日签到状态
        self.logger.info("正在查询纸片人今日打卡状态...")
        status_resp, status_err = await self._api_request("GET", "/economy/check-in/status", token=token)
        if status_err == "timeout":
            return self.timeout_result("查询纸片人签到状态超时")
        if status_resp is None:
            return self.error(status_err or "查询纸片人签到状态失败")

        status_code, status_body = status_resp
        err_code, err_text = _extract_api_error(status_body)
        if status_code != 200:
            if err_code:
                return self.failed(message=err_text, error=err_text)
            return self.error(f"查询签到状态失败: HTTP {status_code}")

        if not isinstance(status_body, dict) or not isinstance(status_body.get("checked_in"), bool):
            return self.unknown(str(status_body), reason="签到状态接口返回了无法识别的结构")

        if status_body["checked_in"]:
            self.logger.info("纸片人今日已完成打卡")
            return self.already_signed(message="今日已完成打卡")

        # 3. 执行每日打卡（禁止状态码重试，避免重复提交）
        self.logger.info("今日尚未打卡，正在提交纸片人网页签到...")
        checkin_resp, checkin_err = await self._api_request(
            "POST",
            "/economy/check-in",
            token=token,
            retry_on_status=False,
        )
        if checkin_err == "timeout":
            return self.timeout_result("提交纸片人签到请求超时")
        if checkin_resp is None:
            return self.error(checkin_err or "纸片人签到请求失败")

        resp_status, payload = checkin_resp
        err_code, err_text = _extract_api_error(payload)

        if err_code == "ALREADY_CHECKED_IN":
            self.logger.info("纸片人返回今日已完成打卡 (ALREADY_CHECKED_IN)")
            return self.already_signed(message="今日已完成打卡")

        if resp_status != 200:
            if err_code:
                return self.failed(message=err_text, error=err_text)
            if resp_status >= 500:
                return self.error(
                    f"服务端返回异常状态 HTTP {resp_status}",
                    message=str(payload)[:200],
                )
            return self.unknown(str(payload), reason=f"签到接口返回非预期状态 HTTP {resp_status}")

        if not isinstance(payload, dict) or (
            "paper_reward" not in payload and "paper_balance" not in payload
        ):
            return self.unknown(str(payload), reason="签到接口返回了无法识别的成功结构")

        paper_reward = _safe_int(payload.get("paper_reward"))
        paper_balance = _safe_int(payload.get("paper_balance"))
        ap_balance = _safe_int(payload.get("ap_balance"))
        ap_granted = _safe_int(payload.get("ap_granted"))
        if ap_granted is None:
            ap_granted = _safe_int(payload.get("ap_reward"))
        streak_days = _safe_int(payload.get("streak_days"))
        streak_rewards = payload.get("streak_rewards")
        ap_reason = str(payload.get("ap_reason") or "").strip()

        self._latest_ap_balance = ap_balance
        extra_info: dict[str, str] = {}
        if ap_balance is not None:
            extra_info["活力值"] = _format_ap(ap_balance, self.ap_max, granted=ap_granted)
        if streak_days is not None and streak_days > 0:
            extra_info["连签"] = f"{streak_days}天"
        if isinstance(streak_rewards, list) and streak_rewards:
            extra_info["里程碑"] = f"已领 {len(streak_rewards)} 项奖励"
        if ap_reason == "WEB_NOT_ACTIVATED":
            extra_info["提示"] = "活力值因未激活暂未发放"
        elif ap_reason == "AP_PAUSED_ARCHIVED":
            extra_info["提示"] = "活力值因封存暂停发放"

        msg_parts = [f"+{paper_reward if paper_reward is not None else 0} {self.points_unit}"]
        if ap_granted is not None and ap_granted > 0:
            msg_parts.append(f"+{ap_granted} 活力值")
        summary_msg = f"打卡成功 ({', '.join(msg_parts)})"

        self.logger.info(
            "纸片人打卡成功: paper_reward=%s, paper_balance=%s, ap_balance=%s, streak_days=%s",
            paper_reward,
            paper_balance,
            ap_balance,
            streak_days,
        )
        return self.success(
            message=summary_msg,
            points_earned=paper_reward,
            total_points=paper_balance,
            extra_info=extra_info,
        )

    async def post_checkin_enrich(self, result: CheckinResult) -> CheckinResult:
        """
        使用当前 JWT 低成本补查钱包余额、连续签到天数与 Emby 账号状态

        可通过服务配置 `options.enrich_info: false` 关闭额外查询（钱包余额与活力值仍会在缺失时补齐）。
        """
        token = self._jwt_token
        if not token:
            return result

        # 1. 补全当前纸币余额与活力值（已签到分支必需）
        if result.total_points is None or "活力值" not in result.extra_info:
            wallet_resp, _ = await self._api_request("GET", "/wallets/me", token=token)
            if wallet_resp and wallet_resp[0] == 200 and isinstance(wallet_resp[1], dict):
                wallet = wallet_resp[1]
                if result.total_points is None:
                    result.total_points = _safe_int(wallet.get("paper_balance"))
                ap_balance = _safe_int(wallet.get("ap_balance"))
                if ap_balance is not None:
                    self._latest_ap_balance = ap_balance
                    if "活力值" not in result.extra_info:
                        result.extra_info["活力值"] = _format_ap(ap_balance, self.ap_max)

        if not self.options.get("enrich_info", True):
            return result

        # 2. 补全连续签到天数
        if "连签" not in result.extra_info:
            streak_resp, _ = await self._api_request("GET", "/economy/check-in/streak-status", token=token)
            if streak_resp and streak_resp[0] == 200 and isinstance(streak_resp[1], dict):
                streak_days = _safe_int(streak_resp[1].get("streak_days"))
                if streak_days is not None and streak_days > 0:
                    result.extra_info["连签"] = f"{streak_days}天"

        # 3. 检查 Emby 开通与健康状态（正常活跃时不产生多余信息）
        emby_resp, _ = await self._api_request("GET", "/emby/me", token=token)
        if emby_resp and emby_resp[0] == 200 and isinstance(emby_resp[1], dict):
            emby_label = _summarize_emby_status(emby_resp[1], self._latest_ap_balance)
            if emby_label:
                result.extra_info["Emby"] = emby_label

        return result

    # ==================== 认证与请求内部方法 ====================

    async def _authenticate(self) -> tuple[Optional[str], Optional[str], str]:
        """按配置模式获取 JWT 令牌，返回 (jwt, error_code, error_message)"""
        auth_mode = str(self.options.get("auth_mode", "auto") or "auto").strip().lower()
        if auth_mode not in ("auto", "bind", "tma"):
            self.logger.warning("未知 auth_mode=%r，回退为 auto", auth_mode)
            auth_mode = "auto"

        last_err_code: Optional[str] = None
        last_err_msg = ""

        # auto 默认优先走 /checkin 链接令牌登录，与手动网页签到流程完全一致
        if auth_mode in ("auto", "bind"):
            token, err_code, err_msg = await self._login_via_bind_command()
            if token:
                return token, None, ""
            last_err_code, last_err_msg = err_code, err_msg
            if auth_mode == "bind" or err_code in FATAL_AUTH_ERROR_CODES:
                return None, err_code, err_msg
            self.logger.info("%s 链接令牌登录未成功（%s），自动降级为 Mini App 登录", self.checkin_command, err_msg)

        if auth_mode in ("auto", "tma"):
            token, err_code, err_msg = await self._login_via_tma()
            if token:
                return token, None, ""
            if err_code is not None:
                return None, err_code, err_msg
            if last_err_code is not None:
                return None, last_err_code, last_err_msg
            return None, None, err_msg or last_err_msg

        return None, last_err_code, last_err_msg

    async def _login_via_tma(self) -> tuple[Optional[str], Optional[str], str]:
        """备选/降级认证通道：Telegram Mini App 静默登录"""
        init_data = await self.session.request_web_app_init_data(
            self.web_app_url,
            from_bot_menu=True,
        )
        if not init_data:
            return None, None, "无法获取 Mini App 认证数据 (tgWebAppData)"

        resp, req_err = await self._api_request(
            "POST",
            "/auth/telegram-tma-login",
            json_body={"init_data": init_data},
            retry_on_status=False,
        )
        if req_err == "timeout":
            return None, AUTH_TIMEOUT_CODE, "Mini App 登录请求超时"
        if resp is None:
            return None, None, req_err or "Mini App 登录请求失败"

        status_code, body = resp
        if status_code == 200 and isinstance(body, dict) and body.get("token"):
            self.logger.debug("纸片人 Mini App 静默登录成功")
            return str(body["token"]), None, ""

        err_code, err_msg = _extract_api_error(body)
        return None, err_code, err_msg or f"Mini App 登录失败 (HTTP {status_code})"

    async def _login_via_bind_command(self) -> tuple[Optional[str], Optional[str], str]:
        """主认证通道（贴合手动签到）：发送 /checkin 提取按钮 URL 中的一次性 token"""
        reply = await self.session.send_and_wait_reply(
            self.checkin_command,
            timeout=self.timeout,
        )
        if reply is None:
            return None, AUTH_TIMEOUT_CODE, f"发送 {self.checkin_command} 后等待机器人回复超时"

        bind_url, bind_token = _extract_bind_info_from_message(reply)
        if not bind_token:
            return None, None, f"未能从 {self.checkin_command} 回复按钮中提取登录令牌"

        resp, req_err = await self._api_request(
            "POST",
            "/auth/telegram-bind",
            json_body={"token": bind_token},
            referer=bind_url or f"{self.site_origin}/bind",
            retry_on_status=False,
        )
        if req_err == "timeout":
            return None, AUTH_TIMEOUT_CODE, "网页绑定令牌登录请求超时"
        if resp is None:
            return None, None, req_err or "网页绑定令牌登录请求失败"

        status_code, body = resp
        if status_code == 200 and isinstance(body, dict) and body.get("token"):
            self.logger.debug("纸片人一次性链接令牌登录成功")
            return str(body["token"]), None, ""

        err_code, err_msg = _extract_api_error(body)
        return None, err_code, err_msg or f"网页绑定令牌登录失败 (HTTP {status_code})"

    async def _api_request(
        self,
        method: str,
        path: str,
        *,
        token: Optional[str] = None,
        json_body: Optional[dict[str, Any]] = None,
        referer: Optional[str] = None,
        retry_on_status: bool = True,
    ) -> tuple[Optional[tuple[int, Any]], Optional[str]]:
        """发送 REST API 请求并安全解析 JSON"""
        url = f"{self.api_base}{path}"
        kwargs: dict[str, Any] = {
            "headers": self._build_headers(
                token,
                referer=referer,
                has_json_body=json_body is not None,
            ),
            "retry_on_status": retry_on_status,
        }
        if json_body is not None:
            kwargs["json"] = json_body

        try:
            response = await self.http.request(method, url, **kwargs)
        except httpx.TimeoutException:
            self.logger.error("纸片人接口请求超时: %s %s", method, path)
            return None, "timeout"
        except Exception as exc:
            self.logger.error("纸片人接口请求异常 (%s %s): %s", method, path, exc)
            return None, f"网络请求异常: {exc}"

        try:
            body: Any = response.json()
        except Exception:
            body = response.text[:300]
        return (response.status_code, body), None


def _extract_bind_info_from_message(message: Any) -> tuple[Optional[str], Optional[str]]:
    """从机器人的内联 URL 按钮中提取合法的 HTTPS /bind?token=... 链接与令牌"""
    for button in get_inline_buttons(message):
        url = getattr(button, "url", None)
        if not url or not isinstance(url, str):
            continue
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.netloc:
            continue
        if not parsed.path.rstrip("/").endswith("/bind"):
            continue
        query = parse_qs(parsed.query)
        tokens = query.get("token")
        if tokens and tokens[0].strip():
            return url, tokens[0].strip()
    return None, None


def _extract_api_error(payload: Any) -> tuple[Optional[str], str]:
    """解析后端标准错误体 `{"error": {"code": "...", "message": "..."}}`"""
    if not isinstance(payload, dict):
        return None, ""
    err = payload.get("error")
    if isinstance(err, dict):
        code = str(err.get("code") or "").strip() or None
        raw_msg = str(err.get("message") or "").strip()
        if code and code in ZPR_ERROR_MESSAGES:
            return code, ZPR_ERROR_MESSAGES[code]
        return code, raw_msg or (code or "接口返回未知错误")
    return None, ""


def _format_ap(ap_balance: int, ap_max: int, *, granted: Optional[int] = None) -> str:
    """格式化活力值展示文本"""
    base = f"{ap_balance}/{ap_max}" if ap_balance <= ap_max else str(ap_balance)
    if granted is not None and granted > 0:
        return f"{base} (+{granted})"
    return base


def _summarize_emby_status(emby: dict[str, Any], ap_balance: Optional[int]) -> Optional[str]:
    """提炼 Emby 账号状态：正常活跃返回 None，未开通或异常状态返回简洁告警"""
    if not emby.get("is_bound", False):
        return "未开通"
    if emby.get("is_banned"):
        return "已封禁"
    if emby.get("is_admin_disabled"):
        return "已禁用"
    if emby.get("archived_at"):
        return "已封存"

    status = str(emby.get("status") or "").upper()
    if status == "DORMANT" or (ap_balance is not None and ap_balance <= 0):
        return "欠费停机(需续命)"
    if status and status != "ACTIVE":
        return status
    return None


def _safe_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
