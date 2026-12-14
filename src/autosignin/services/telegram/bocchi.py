"""
結束バンド（Bocchi）Emby 签到服务

交互模式：Telegram Mini App 认证 + HTTP API + Cloudflare Turnstile v2（MiniAppApiFlow）
机器人：@Bocchi_the_Roc_bot
详细流程文档：doc/bocchi.md

流程：
1. 通过 RequestWebView 静默获取 /telegram-miniapp 的 tgWebAppData（initData）；
2. 直连调用 GET /api/telegram-miniapp/checkin/status 查询今日是否已签到与货币单位（STARRY）；
3. 若未签到：
   - 可选预查 GET /api/settings/site/public 确认 signInEnabled 开关；
   - 查询 GET /api/settings/verification/public 确认 checkin 动作的人机验证策略：
     * none / 未启用：直接提交签到；
     * cloudflare_turnstile_v2：调用 cf-clearance-scraper (mode="turnstile-min") 获取 token；
     * custom_captcha：调用图形验证码接口并复用框架 AI 视觉识别完成校验；
   - 调用 POST /api/telegram-miniapp/checkin 提交签到（禁用状态码自动重试）；
4. 签到成功或已签到后，按需补查 POST /api/telegram-miniapp/auth 与
   POST /api/telegram-miniapp/emby-accounts 更新最新 STARRY 余额、会员等级与 Emby 到期时间
   （补查失败静默降级，绝不影响主签到结果）；
5. 日常全链路使用桌面 Chrome UA 直连，仅在实际触发全页 Cloudflare 质询页（403/503）时，
   按需调用 cf-clearance-scraper (mode="waf-session") 获取 cf_clearance 与浏览器头后重试一次。
"""
import base64
from datetime import datetime, timezone
import json
import re
from typing import Any, Optional
from urllib.parse import parse_qs

import httpx

from ...core.matcher import truncate_text
from ...core.registry import register_service
from ...core.result import CheckinResult
from ...core.utils import extract_origin, is_valid_http_url, parse_bool, safe_int
from ...flows.miniapp_api import MiniAppApiFlow

# 规范化 ISO 8601 小数秒，兼容 Python 3.10+ fromisoformat
_ISO_FRACTION_RE = re.compile(r"(\.\d+)(?=(?:[zZ]|[+-]\d{2}:\d{2})?$)")
# 识别“今日已签到”语义的兜底模式
_ALREADY_PATTERNS = ("已签到", "已经签到", "重复签到", "already checked in", "already signed")
# 从 cf-clearance-scraper waf-session 响应 headers 中安全透传的指纹头（跳过 null 与仅导航头）
_WAF_PASSTHROUGH_HEADERS = (
    "sec-ch-ua",
    "sec-ch-ua-mobile",
    "sec-ch-ua-platform",
    "accept-language",
)
# 序列化未知响应或错误摘要时必须脱敏的敏感字段名
_SENSITIVE_KEYS = frozenset({
    "password",
    "token",
    "authtoken",
    "email",
    "telegramid",
    "tgid",
    "username",
    "embyid",
    "embyusername",
    "initdata",
    "secret",
    "apikey",
    "verificationtoken",
    "url",
    "serverurl",
    "userconnectionurls",
    "ip",
    "lastloginip",
    "photo_url",
})


@register_service("bocchi", channel="telegram")
class BocchiHandler(MiniAppApiFlow):
    """結束バンド（Bocchi）Emby 签到处理器"""

    points_unit = "STARRY"
    web_app_url = "https://mambo-hachimi.biliblili.uk/telegram-miniapp"
    api_base = "https://mambo-hachimi.biliblili.uk"
    from_bot_menu = False
    mark_read_on_finish = False

    status_endpoint = "/api/telegram-miniapp/checkin/status"
    checkin_endpoint = "/api/telegram-miniapp/checkin"
    auth_endpoint = "/api/telegram-miniapp/auth"
    emby_accounts_endpoint = "/api/telegram-miniapp/emby-accounts"
    site_settings_endpoint = "/api/settings/site/public"
    verification_settings_endpoint = "/api/settings/verification/public"
    captcha_generate_endpoint = "/api/captcha/generate?action=checkin"
    captcha_verify_endpoint = "/api/captcha/verify"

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
            if custom_api_base.endswith("/api"):
                custom_api_base = custom_api_base[: -len("/api")]
            self.api_base = custom_api_base
            if not has_custom_web_app:
                self.web_app_url = f"{custom_api_base}/telegram-miniapp"

        # 解析 ZFC-Digital/cf-clearance-scraper 配置（支持字符串地址或完整字典）
        (
            self.scraper_endpoint,
            self.scraper_auth_token,
            self.scraper_proxy,
            self.scraper_timeout,
            self._scraper_config_error,
            proxy_warn,
        ) = _parse_scraper_options(self.options.get("cf_clearance_scraper"))
        if proxy_warn:
            self.logger.warning("%s", proxy_warn)

        # 运行期内按需过全页 CF 盾获取到的临时会话（平时全直连，绝不主动预热）
        self._cf_cookie_header: str = ""
        self._active_user_agent: str = self.user_agent
        self._waf_extra_headers: dict[str, str] = {}
        self._waf_clearance_attempted: bool = False

    def _build_headers(
        self,
        init_data: Optional[str] = None,
        *,
        is_json: bool = False,
    ) -> dict[str, str]:
        origin = extract_origin(self.web_app_url) or self.api_base
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Referer": self.web_app_url,
            "Origin": origin,
            "User-Agent": self._active_user_agent,
        }
        headers.update(self._waf_extra_headers)
        if init_data:
            headers["X-Telegram-Init-Data"] = init_data
        if is_json:
            headers["Content-Type"] = "application/json"
        if self._cf_cookie_header:
            headers["Cookie"] = self._cf_cookie_header
        return headers

    def _build_scraper_payload(
        self,
        mode: str,
        *,
        site_key: Optional[str] = None,
    ) -> dict[str, Any]:
        """严格按 ZFC-Digital/cf-clearance-scraper 的 AJV Schema 构造请求体（剥离 #fragment 避免拦截失配）"""
        payload: dict[str, Any] = {
            "mode": mode,
            "url": self.web_app_url.split("#", 1)[0],
        }
        if site_key:
            payload["siteKey"] = site_key
        if self.scraper_auth_token:
            payload["authToken"] = self.scraper_auth_token
        if self.scraper_proxy:
            payload["proxy"] = self.scraper_proxy
        return payload

    async def checkin_with_init_data(self, init_data: str) -> CheckinResult:
        # 多账号共用 RetryAsyncClient 时隔离目标域名的 server_name_session Cookie
        self.http.clear_domain_cookies(self.api_base)
        try:
            return await self._run_checkin_flow(init_data)
        finally:
            self.http.clear_domain_cookies(self.api_base)

    async def _run_checkin_flow(self, init_data: str) -> CheckinResult:
        enrich_info = parse_bool(self.options.get("enrich_info", True), default=True)
        check_site_config = parse_bool(self.options.get("check_site_config", True), default=True)
        telegram_id = _extract_telegram_id(init_data)

        # 1. 直连查询今日签到状态
        self.logger.info("正在查询 Bocchi 今日签到状态...")
        status_data, status_err = await self._fetch_checkin_status(init_data)
        if status_data is None:
            return status_err or self.error("无法获取 Bocchi 签到状态")

        unit = str(status_data.get("currencyUnit") or "").strip()
        if unit:
            self.points_unit = unit

        if status_data.get("hasCheckedInToday") is True:
            balance, extra = await self._try_enrich_account(
                init_data, telegram_id, enrich_info=enrich_info
            )
            _fill_already_signed_extra(extra, status_data, self.points_unit)
            self.logger.info("Bocchi 今日已签到，当前%s: %s", self.points_unit, balance)
            return self.already_signed(
                message="今日已签到",
                total_points=balance,
                extra_info=extra,
            )

        # 2. 可选检查全站签到开关
        if check_site_config:
            site_enabled = await self._is_checkin_enabled()
            if site_enabled is False:
                self.logger.warning("Bocchi 站点配置显示当前未开放签到 (signInEnabled=false)")
                return self.failed(message="站点暂未开放签到", error="站点暂未开放签到")

        # 3. 检查并完成人机验证
        verify_token, verify_err = await self._resolve_verification_token()
        if verify_err is not None:
            return verify_err

        # 4. 提交签到（禁用状态码自动重试，避免重复提交）
        self.logger.info("正在提交 Bocchi 每日签到...")
        body: dict[str, Any] = {}
        if verify_token:
            body["verificationToken"] = verify_token

        resp, err_kind = await self._api_request(
            "POST",
            self.checkin_endpoint,
            init_data=init_data,
            json_body=body,
            retry_on_status=False,
        )
        if err_kind == "timeout":
            return self.timeout_result("提交 Bocchi 签到请求超时")
        if resp is None:
            return self.error(err_kind or "Bocchi 签到请求失败")

        status_code, payload = resp
        if status_code == 429:
            return self.failed(
                message="请求达到频率限制，请稍后重试",
                error="签到触发频率限制 (HTTP 429)",
            )
        if status_code == 401:
            msg = _extract_api_message(payload) or "Telegram 授权已失效"
            return self.failed(message=msg, error=f"Bocchi 授权失效: {msg}")

        # 5. 判定签到结果
        if status_code == 200 and isinstance(payload, dict) and payload.get("success") is True:
            resp_unit = str(payload.get("currencyUnit") or "").strip()
            if resp_unit:
                self.points_unit = resp_unit

            earned = _safe_number(payload.get("amount"))
            if earned is None or earned < 0:
                return self.unknown(
                    _sanitize_payload_snippet(payload),
                    reason="Bocchi 签到成功响应缺少合法奖励数值 (amount)",
                )

            balance_from_resp = _safe_number(payload.get("balance"))
            if enrich_info or balance_from_resp is None:
                refreshed_balance, extra = await self._try_enrich_account(
                    init_data, telegram_id, enrich_info=enrich_info
                )
            else:
                refreshed_balance, extra = None, {}
            final_balance = refreshed_balance if refreshed_balance is not None else balance_from_resp

            self.logger.info(
                "Bocchi 签到成功! 获得 +%s %s，当前余额: %s",
                _format_number(earned),
                self.points_unit,
                final_balance,
            )
            return self.success(
                message=f"签到成功 (+{_format_number(earned)} {self.points_unit})",
                points_earned=earned,
                total_points=final_balance,
                extra_info=extra,
            )

        error_msg = _extract_api_message(payload)

        # 重复签到实测返回 HTTP 400 + {"success": false, "hasCheckedIn": true, "amount": ..., "balance": ...}
        if isinstance(payload, dict) and payload.get("hasCheckedIn") is True:
            resp_balance = _safe_number(payload.get("balance"))
            if enrich_info or resp_balance is None:
                enriched_balance, extra = await self._try_enrich_account(
                    init_data, telegram_id, enrich_info=enrich_info
                )
            else:
                enriched_balance, extra = None, {}
            _fill_already_signed_extra(extra, payload, self.points_unit)
            return self.already_signed(
                message=error_msg or "今日已签到",
                total_points=enriched_balance if enriched_balance is not None else resp_balance,
                extra_info=extra,
            )

        # 若返回已签到文案但未带 hasCheckedIn 字段，二次核验 checkin/status 防止误报
        if error_msg and _looks_like_already_signed(error_msg):
            rechecked, _ = await self._fetch_checkin_status(init_data, retry_on_status=False)
            if rechecked is not None and rechecked.get("hasCheckedInToday") is True:
                balance, extra = await self._try_enrich_account(
                    init_data, telegram_id, enrich_info=enrich_info
                )
                _fill_already_signed_extra(extra, rechecked, self.points_unit)
                return self.already_signed(
                    message=error_msg,
                    total_points=balance,
                    extra_info=extra,
                )

        if error_msg:
            return self.failed(message=error_msg, error=error_msg)
        if status_code >= 500:
            return self.error(
                f"Bocchi 签到服务端异常: HTTP {status_code}",
                message=_sanitize_payload_snippet(payload),
            )
        return self.unknown(
            _sanitize_payload_snippet(payload),
            reason=f"Bocchi 签到接口返回无法识别的响应 (HTTP {status_code})",
        )

    async def _fetch_checkin_status(
        self,
        init_data: str,
        *,
        retry_on_status: bool = True,
    ) -> tuple[Optional[dict[str, Any]], Optional[CheckinResult]]:
        """查询 /api/telegram-miniapp/checkin/status 并精确归类异常状态"""
        resp, err_kind = await self._api_request(
            "GET",
            self.status_endpoint,
            init_data=init_data,
            retry_on_status=retry_on_status,
        )
        if err_kind == "timeout":
            return None, self.timeout_result("查询 Bocchi 签到状态超时")
        if resp is None:
            return None, self.error(err_kind or "获取 Bocchi 签到状态失败")

        status_code, payload = resp
        if status_code == 429:
            return None, self.failed(
                message="请求达到频率限制，请稍后重试",
                error="查询签到状态触发频率限制 (HTTP 429)",
            )

        api_msg = _extract_api_message(payload)
        if status_code in (400, 401, 403):
            detail = api_msg or f"HTTP {status_code}"
            return None, self.failed(
                message=detail,
                error=f"Bocchi 认证或访问校验失败: {detail}",
            )
        if status_code != 200:
            return None, self.error(
                f"获取 Bocchi 签到状态失败: HTTP {status_code}",
                message=api_msg or _sanitize_payload_snippet(payload),
            )
        if not isinstance(payload, dict) or payload.get("success") is not True:
            if api_msg:
                return None, self.failed(message=api_msg, error=api_msg)
            return None, self.unknown(
                _sanitize_payload_snippet(payload),
                reason="Bocchi 签到状态响应格式异常",
            )
        if "hasCheckedInToday" not in payload:
            return None, self.unknown(
                _sanitize_payload_snippet(payload),
                reason="Bocchi 签到状态响应缺少 hasCheckedInToday 字段",
            )
        return payload, None

    async def _is_checkin_enabled(self) -> Optional[bool]:
        """查询站点公共配置中的 signInEnabled（非阻塞预检，异常返回 None 不拦截）"""
        resp, err_kind = await self._api_request(
            "GET",
            self.site_settings_endpoint,
            init_data=None,
            retry_on_status=False,
        )
        if err_kind or resp is None:
            self.logger.debug("查询 Bocchi 站点配置失败（跳过预检）: %s", err_kind)
            return None

        status_code, payload = resp
        if status_code != 200 or not isinstance(payload, dict):
            return None

        unit = str(payload.get("currencyUnit") or "").strip()
        if unit:
            self.points_unit = unit

        if "signInEnabled" not in payload:
            return None
        return parse_bool(payload.get("signInEnabled"), default=True)

    async def _resolve_verification_token(self) -> tuple[Optional[str], Optional[CheckinResult]]:
        """根据服务端 /api/settings/verification/public 配置完成对应人机验证"""
        resp, err_kind = await self._api_request(
            "GET",
            self.verification_settings_endpoint,
            init_data=None,
            retry_on_status=False,
        )
        if err_kind == "timeout":
            return None, self.timeout_result("获取 Bocchi 人机验证配置超时")
        if resp is None:
            return None, self.error(err_kind or "获取 Bocchi 人机验证配置失败")

        status_code, payload = resp
        if status_code != 200 or not isinstance(payload, dict):
            return None, self.error(
                f"获取 Bocchi 人机验证配置异常: HTTP {status_code}",
                message=_sanitize_payload_snippet(payload),
            )

        checkin_cfg = payload.get("checkin")
        if not isinstance(checkin_cfg, dict):
            return None, None

        v_type = str(checkin_cfg.get("type") or "none").strip().lower()
        enabled = parse_bool(checkin_cfg.get("enabled", True), default=True)
        if not enabled or v_type in ("", "none"):
            self.logger.info("Bocchi 签到未启用人机验证，直接提交签到")
            return None, None

        if v_type in ("cloudflare_turnstile_v2", "cloudflare_turnstile_v3"):
            site_key = str(checkin_cfg.get("siteKey") or "").strip()
            if not site_key:
                return None, self.error("站点启用了 Cloudflare Turnstile，但未返回 siteKey")
            return await self._solve_turnstile(site_key)

        if v_type == "custom_captcha":
            return await self._solve_custom_captcha()

        return None, self.failed(
            message=f"暂不支持的人机验证类型: {v_type}",
            error=f"Bocchi 签到启用了未支持的人机验证类型: {v_type}",
        )

    async def _solve_turnstile(self, site_key: str) -> tuple[Optional[str], Optional[CheckinResult]]:
        """调用 cf-clearance-scraper 的 turnstile-min 模式求解一次性 Turnstile Token"""
        if self._scraper_config_error:
            self.logger.error("%s", self._scraper_config_error)
            return None, self.error(self._scraper_config_error)
        if not self.scraper_endpoint:
            reason = (
                "站点签到启用了 Cloudflare Turnstile v2 人机验证，"
                "请在 options.cf_clearance_scraper 中配置服务地址"
            )
            self.logger.warning("%s", reason)
            return None, self.failed(message=reason, error=reason)

        self.logger.info("正在通过 cf-clearance-scraper (turnstile-min) 求解 Turnstile 验证...")
        try:
            response = await self.http.post(
                self.scraper_endpoint,
                json=self._build_scraper_payload("turnstile-min", site_key=site_key),
                timeout=float(self.scraper_timeout),
                retry_on_status=False,
            )
        except httpx.TimeoutException:
            return None, self.timeout_result(
                f"cf-clearance-scraper 求解 Turnstile 超时 ({self.scraper_timeout}s)"
            )
        except Exception as exc:
            return None, self.error(f"调用 cf-clearance-scraper 失败: {exc}")

        try:
            data = response.json()
        except Exception:
            return None, self.error(
                f"cf-clearance-scraper 返回非 JSON 响应 (HTTP {response.status_code})"
            )

        if response.status_code == 200 and isinstance(data, dict) and data.get("code") == 200:
            token = data.get("token")
            if isinstance(token, str) and len(token.strip()) >= 10:
                return token.strip(), None
            return None, self.error("cf-clearance-scraper 返回 200 但缺少合法 token")

        if response.status_code == 401:
            return None, self.error("cf-clearance-scraper 鉴权失败 (HTTP 401)，请核对 auth_token")
        if response.status_code == 429:
            return None, self.failed(
                message="cf-clearance-scraper 并发已满，请稍后重试",
                error="cf-clearance-scraper 并发超限 (HTTP 429)",
            )

        # 注：cf-clearance-scraper 内部 reject 字符串时响应仅含 {"code": 500} 而无 message 字段
        err_detail = _extract_api_message(data) or f"HTTP {response.status_code}（求解超时或浏览器未就绪）"
        return None, self.failed(
            message=f"Turnstile 求解失败: {err_detail}",
            error=f"cf-clearance-scraper 求解失败: {err_detail}",
        )

    async def _solve_custom_captcha(self) -> tuple[Optional[str], Optional[CheckinResult]]:
        """当站点切换为 custom_captcha 时，复用框架 VisionRecognizer 自动识别图形验证码"""
        if self.vision is None:
            return None, self.error("站点启用了图形验证码 (custom_captcha)，但未配置 AI 视觉识别")

        raw_retries = safe_int(self.options.get("max_captcha_retries"))
        max_retries = max(1, raw_retries) if raw_retries is not None else 3
        for attempt in range(1, max_retries + 1):
            gen_resp, err_kind = await self._api_request(
                "GET",
                self.captcha_generate_endpoint,
                init_data=None,
                retry_on_status=False,
            )
            if err_kind == "timeout":
                return None, self.timeout_result("获取图形验证码超时")
            if gen_resp is None:
                return None, self.error(err_kind or "获取图形验证码失败")

            _, gen_payload = gen_resp
            data = gen_payload.get("data") if isinstance(gen_payload, dict) else None
            if not isinstance(data, dict) or not data.get("imageData") or not data.get("sessionId"):
                return None, self.error("图形验证码接口返回格式异常")

            session_id = str(data["sessionId"])
            image_bytes = _decode_data_url_image(str(data["imageData"]))
            if not image_bytes:
                return None, self.error("无法解码图形验证码图片数据")

            answer = await self.vision.recognize(
                image_bytes,
                "请直接输出图片中的验证码内容（仅输出最终结果，不要任何解释或多余符号）。",
            )
            cleaned = (answer or "").strip()
            if not cleaned:
                self.logger.warning("图形验证码第 %d/%d 次识别为空，重试中...", attempt, max_retries)
                continue

            verify_resp, verify_err = await self._api_request(
                "POST",
                self.captcha_verify_endpoint,
                init_data=None,
                json_body={"action": "checkin", "answer": cleaned, "sessionId": session_id},
                retry_on_status=False,
            )
            if verify_err or verify_resp is None:
                continue
            v_code, v_payload = verify_resp
            if v_code == 200 and isinstance(v_payload, dict) and v_payload.get("success") is True:
                return session_id, None

            self.logger.warning("图形验证码第 %d/%d 次校验未通过，重试中...", attempt, max_retries)

        return None, self.failed(
            message="图形验证码校验多次失败",
            error=f"custom_captcha 连续 {max_retries} 次校验失败",
        )

    async def _try_enrich_account(
        self,
        init_data: str,
        telegram_id: str,
        *,
        enrich_info: bool,
    ) -> tuple[Optional[int | float], dict[str, str]]:
        """低成本补查余额、会员等级与 Emby 到期时间（异常全部静默降级）"""
        if not telegram_id:
            return None, {}

        balance: Optional[int | float] = None
        extra: dict[str, str] = {}

        # 1. 查询用户余额与会员等级
        try:
            auth_resp, auth_err = await self._api_request(
                "POST",
                self.auth_endpoint,
                init_data=None,
                json_body={"telegramId": telegram_id, "initData": init_data},
                retry_on_status=False,
            )
            if not auth_err and auth_resp is not None:
                code, payload = auth_resp
                user = payload.get("user") if (code == 200 and isinstance(payload, dict)) else None
                if isinstance(user, dict):
                    balance = _safe_number(user.get("rCoin"))
                    if enrich_info:
                        level_label = _format_membership(user)
                        if level_label:
                            extra["会员等级"] = level_label
        except Exception as exc:
            self.logger.warning("补查 Bocchi 用户余额异常（已静默降级）: %s", exc)

        if not enrich_info:
            return balance, extra

        # 2. 查询 Emby 账号激活与到期信息
        try:
            emby_resp, emby_err = await self._api_request(
                "POST",
                self.emby_accounts_endpoint,
                init_data=None,
                json_body={"telegramId": telegram_id, "initData": init_data},
                retry_on_status=False,
            )
            if not emby_err and emby_resp is not None:
                code, payload = emby_resp
                accounts = payload.get("accounts") if (code == 200 and isinstance(payload, dict)) else None
                if isinstance(accounts, list) and accounts:
                    _append_emby_extra(extra, accounts)
        except Exception as exc:
            self.logger.warning("补查 Bocchi Emby 账号状态异常（已静默降级）: %s", exc)

        return balance, extra

    async def _try_waf_session_clearance(self) -> bool:
        """
        仅在直连遇到全页 Cloudflare 质询页（403/503）时按需触发：
        调用 cf-clearance-scraper (mode="waf-session") 获取 cookies 与匹配浏览器 headers
        """
        if self._waf_clearance_attempted or not self.scraper_endpoint:
            return False

        self._waf_clearance_attempted = True
        self.logger.info("检测到全页 Cloudflare 质询拦截，按需调用 cf-clearance-scraper (waf-session)...")
        try:
            resp = await self.http.post(
                self.scraper_endpoint,
                json=self._build_scraper_payload("waf-session"),
                timeout=float(self.scraper_timeout),
                retry_on_status=False,
            )
            data = resp.json()
        except Exception as exc:
            self.logger.warning("调用 cf-clearance-scraper (waf-session) 失败（已忽略）: %s", exc)
            return False

        if resp.status_code != 200 or not isinstance(data, dict) or data.get("code") != 200:
            return False

        cookies = data.get("cookies")
        if isinstance(cookies, list):
            pairs = [
                f"{c['name']}={c['value']}"
                for c in cookies
                if isinstance(c, dict) and c.get("name") and c.get("value") is not None
            ]
            if pairs:
                # 清理共享 CookieJar 中该域名的旧会话，避免与手动注入的 Cookie 冲突
                self.http.clear_domain_cookies(self.api_base)
                self._cf_cookie_header = "; ".join(pairs)

        raw_headers = data.get("headers")
        if isinstance(raw_headers, dict):
            lowered = {str(k).lower(): v for k, v in raw_headers.items()}
            ua = lowered.get("user-agent")
            if isinstance(ua, str) and ua.strip():
                self._active_user_agent = ua.strip()

            # 安全透传客户端指纹头（过滤 wafSession.js 中可能为 null 的 accept-language）
            extra_headers: dict[str, str] = {}
            for key in _WAF_PASSTHROUGH_HEADERS:
                val = lowered.get(key)
                if isinstance(val, str) and val.strip():
                    extra_headers[key] = val.strip()
            self._waf_extra_headers = extra_headers

        return bool(self._cf_cookie_header)

    async def _api_request(
        self,
        method: str,
        endpoint: str,
        *,
        init_data: Optional[str],
        json_body: Optional[dict[str, Any]] = None,
        retry_on_status: bool = True,
    ) -> tuple[Optional[tuple[int, Any]], Optional[str]]:
        """统一执行直连 HTTP 请求，仅在触发全页 CF 盾时按需回退 waf-session"""
        url = f"{self.api_base}{endpoint}"
        for attempt in range(2):
            headers = self._build_headers(init_data, is_json=(json_body is not None))
            # 当首轮探测且配置了 scraper 时，关闭 503/429 状态码盲重试，以便遇到 503 CF 盾立刻切 waf-session
            first_probe_skip_status_retry = attempt == 0 and bool(self.scraper_endpoint)
            kwargs: dict[str, Any] = {
                "headers": headers,
                "retry_on_status": False if first_probe_skip_status_retry else retry_on_status,
            }
            if json_body is not None:
                kwargs["json"] = json_body

            try:
                response = await self.http.request(method.upper(), url, **kwargs)
            except httpx.TimeoutException as exc:
                self.logger.warning("Bocchi %s %s 请求超时: %s", method, endpoint, exc)
                return None, "timeout"
            except Exception as exc:
                self.logger.error("Bocchi %s %s 请求异常: %s", method, endpoint, exc)
                return None, f"请求 Bocchi 接口异常: {exc}"

            if (
                attempt == 0
                and self.scraper_endpoint
                and _is_cloudflare_page_challenge(response)
                and await self._try_waf_session_clearance()
            ):
                continue

            # 若非 CF 盾但原请求允许状态码重试且命中临时 408/5xx，补一次带退避的标准重试
            if (
                first_probe_skip_status_retry
                and retry_on_status
                and response.status_code in (408, 500, 502, 503, 504)
            ):
                continue

            try:
                body: Any = response.json()
            except Exception:
                body = response.text
            return (response.status_code, body), None

        return None, "请求 Bocchi 接口失败"


def _parse_scraper_options(
    raw: Any,
) -> tuple[str, str, Optional[dict[str, Any]], int, str, str]:
    """
    解析 options.cf_clearance_scraper 配置，返回:
    (endpoint, auth_token, proxy, timeout, config_error, proxy_warning)

    支持两种写法：
    1. 字符串简写："http://2.26.201.173:3000"
    2. 字典写法：{"url": "...", "auth_token": "...", "timeout": 70, "proxy": {...}}
    """
    default_timeout = 70  # 对齐服务端默认 timeOut=60000ms 并预留网络余量
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return "", "", None, default_timeout, "", ""

    if isinstance(raw, str):
        base = raw.strip().rstrip("/")
        if not is_valid_http_url(base):
            return (
                "",
                "",
                None,
                default_timeout,
                "options.cf_clearance_scraper 地址无效（需以 http:// 或 https:// 开头）",
                "",
            )
        endpoint = base if base.endswith("/cf-clearance-scraper") else f"{base}/cf-clearance-scraper"
        return endpoint, "", None, default_timeout, "", ""

    if not isinstance(raw, dict):
        return (
            "",
            "",
            None,
            default_timeout,
            "options.cf_clearance_scraper 格式无效（应为 URL 字符串或字典）",
            "",
        )

    base = str(raw.get("url") or "").strip().rstrip("/")
    if not is_valid_http_url(base):
        return (
            "",
            "",
            None,
            default_timeout,
            "options.cf_clearance_scraper 缺少有效的 url 字段（需以 http:// 或 https:// 开头）",
            "",
        )
    endpoint = base if base.endswith("/cf-clearance-scraper") else f"{base}/cf-clearance-scraper"

    auth_token = str(raw.get("auth_token") or raw.get("authToken") or "").strip()
    timeout_val = safe_int(raw.get("timeout"))
    effective_timeout = max(15, timeout_val) if timeout_val is not None else default_timeout

    proxy: Optional[dict[str, Any]] = None
    proxy_warn = ""
    raw_proxy = raw.get("proxy")
    if raw_proxy is not None:
        if isinstance(raw_proxy, dict):
            host = str(raw_proxy.get("host") or "").strip()
            port = safe_int(raw_proxy.get("port"))
            if host and port is not None and port > 0:
                proxy = {"host": host, "port": port}
                username = str(raw_proxy.get("username") or "").strip()
                password = str(raw_proxy.get("password") or "").strip()
                if username:
                    proxy["username"] = username
                if password:
                    proxy["password"] = password
            else:
                proxy_warn = "options.cf_clearance_scraper.proxy 缺少合法的 host 或正整数 port，已忽略代理配置"
        else:
            proxy_warn = "options.cf_clearance_scraper.proxy 应为字典对象，已忽略代理配置"

    return endpoint, auth_token, proxy, effective_timeout, "", proxy_warn


def _fill_already_signed_extra(
    extra: dict[str, str],
    payload: dict[str, Any],
    points_unit: str,
) -> None:
    """统一填充已签到状态下的今日已获与签到时间字段"""
    today_amount = _safe_number(payload.get("amount"))
    if today_amount is not None and today_amount > 0:
        extra.setdefault("今日已获", f"+{_format_number(today_amount)} {points_unit}")
    checkin_time = _format_local_datetime(payload.get("checkInTime"))
    if checkin_time:
        extra.setdefault("签到时间", checkin_time)


def _extract_telegram_id(init_data: str) -> str:
    """从 tgWebAppData 中解析当前用户的 Telegram 数字 ID"""
    if not init_data:
        return ""
    try:
        qs = parse_qs(init_data)
        user_raw = (qs.get("user") or [""])[0]
        if not user_raw:
            return ""
        user_obj = json.loads(user_raw)
        uid = user_obj.get("id")
        return str(uid) if uid is not None else ""
    except Exception:
        return ""


def _safe_number(value: Any) -> Optional[int | float]:
    """安全解析整数或浮点数（保留最多 2 位小数，排除 bool 与 NaN/Inf）"""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    rounded = round(num, 2)
    return int(rounded) if rounded.is_integer() else rounded


def _format_number(value: int | float) -> str:
    if isinstance(value, int):
        return str(value)
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _extract_api_message(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("message", "error", "detail"):
            val = payload.get(key)
            if val is not None and str(val).strip():
                return str(val).strip()
    return ""


def _looks_like_already_signed(text: str) -> bool:
    lowered = text.lower()
    return any(pattern in lowered for pattern in _ALREADY_PATTERNS)


def _is_cloudflare_page_challenge(response: httpx.Response) -> bool:
    """判断响应是否为全页 Cloudflare 质询拦截页"""
    if response.status_code not in (403, 503):
        return False
    cf_mitigated = (response.headers.get("cf-mitigated") or "").lower()
    if "challenge" in cf_mitigated:
        return True
    content_type = (response.headers.get("content-type") or "").lower()
    if "text/html" in content_type:
        body_lower = response.text[:1500].lower()
        return (
            "just a moment" in body_lower
            or "cf-browser-verification" in body_lower
            or "challenges.cloudflare.com" in body_lower
        )
    return False


def _decode_data_url_image(data_url: str) -> Optional[bytes]:
    """解码 base64 data URL 为图片字节流"""
    if not data_url:
        return None
    raw = data_url.split(",", 1)[1] if "," in data_url else data_url
    try:
        return base64.b64decode(raw)
    except Exception:
        return None


def _parse_utc_datetime(raw: Any) -> Optional[datetime]:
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
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _format_local_datetime(raw: Any) -> str:
    dt = _parse_utc_datetime(raw)
    if dt is not None:
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    return str(raw).strip() if raw else ""


def _format_membership(user: dict[str, Any]) -> str:
    membership = user.get("membership")
    level = user.get("level")
    name = ""
    if isinstance(membership, dict):
        name = str(membership.get("name") or "").strip()
        if level is None:
            level = membership.get("level")
    if name and level is not None:
        return f"{name} (Lv.{level})"
    if name:
        return name
    if level is not None:
        return f"Lv.{level}"
    return ""


def _append_emby_extra(
    extra: dict[str, str],
    accounts: list[Any],
    *,
    now_utc: Optional[datetime] = None,
) -> None:
    """从 emby-accounts 列表提取脱敏后的到期时间与异常状态"""
    primary = next((acc for acc in accounts if isinstance(acc, dict)), None)
    if primary is None:
        return

    current = now_utc or datetime.now(timezone.utc)
    is_active = primary.get("isActive")
    status = str(primary.get("status") or "").strip().lower()
    expire_raw = primary.get("activateTo")

    if expire_raw:
        expire_dt = _parse_utc_datetime(expire_raw)
        if expire_dt is not None and expire_dt <= current:
            extra["到期"] = "已过期"
        else:
            extra["到期"] = _format_local_datetime(expire_raw)

    if is_active is False:
        extra["Emby"] = "未激活"
    elif status and status != "normal":
        extra["Emby"] = status


def _redact_sensitive(obj: Any) -> Any:
    """递归脱敏响应体中的敏感凭据与个人信息"""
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
