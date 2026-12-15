"""
2DFan 外部 HTTP 签到服务

交互模式：独立外部 HTTP API 签到（BaseHttpHandler，不依赖 Telegram 账号）
处理器注册名：2dfan
详细文档：doc/2dfan.md

支持两种认证方式（均不落盘缓存凭据，流程前后定向清理同域 Cookie）：
1. Cookie 直签模式（推荐，零登录请求）：
   - 配置 `options.signing_key` 与 `options.cookie`（支持 `_project_hgc_session=...`、
     完整 Cookie 串、Set-Cookie 整行或裸 `_project_hgc_session` 值）；
   - 可选配置 `options.user_id` 用于签到后调用 `GET /api/users/{user_id}` 补全总积分与连签统计；
   - 若 Cookie 失效（HTTP 401）：仅配 Cookie 时直接返回 `FAILED` 提示更新 Cookie；
     若同时配置了 `username` + `password`，则自动回退登录一次后重试签到并在推送提示。
2. 账密登录模式：
   - 配置 `options.signing_key`、`options.username`（兼容 `login`）、`options.password`；
   - 每次运行调用 `POST /api/users/sign_in` 获取会话 Cookie 与 `user_id` 后签到并补查总积分，
     且不调用登出接口以免影响移动端会话。
"""
import asyncio
import hashlib
import hmac
import re
import secrets
import string
import time
from typing import Any, Mapping, Optional

import httpx

from ...core.matcher import truncate_text
from ...core.registry import register_service
from ...core.result import CheckinResult
from ...core.utils import is_valid_http_url, parse_bool, safe_int
from ...flows.base import BaseHttpHandler

DEFAULT_BASE_URL = "https://api-gate-v2.acghost.vip"
APP_ID = "app2dfan_official"
API_VERSION = "2"
SESSION_COOKIE_NAME = "_project_hgc_session"
_NONCE_ALPHABET = string.ascii_letters + string.digits
_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
# 粘贴 Set-Cookie 响应头时需要剥离的属性名（小写）
_SET_COOKIE_ATTRS = frozenset({
    "path",
    "domain",
    "expires",
    "max-age",
    "samesite",
    "secure",
    "httponly",
    "partitioned",
    "priority",
})


def _filter_cookie_pairs(raw: str) -> str:
    """过滤掉误粘贴的 Set-Cookie 属性，仅保留合法的 Cookie 键值对"""
    pairs: list[str] = []
    for segment in raw.split(";"):
        part = segment.strip()
        if not part or "=" not in part:
            continue
        name, _val = part.split("=", 1)
        if name.strip().lower() in _SET_COOKIE_ATTRS:
            continue
        pairs.append(part)
    return "; ".join(pairs)


def normalize_cookie_header(raw_cookie: str) -> str:
    """
    标准化用户配置的 Cookie 字符串

    兼容写法：
    - `_project_hgc_session=xxx`（含误贴 `Cookie:` / `Set-Cookie:` 前缀、换行或 `Path/HttpOnly` 属性）
    - `other=yyy; _project_hgc_session=xxx`
    - 仅粘贴了 `_project_hgc_session` 裸值（含 URL 解码后的 `==` 填充，自动补全名称前缀）
    """
    # 合并多行折行粘贴，防止控制字符触发 httpx 非法 Header 异常
    cleaned = "".join(line.strip() for line in raw_cookie.splitlines()).strip()
    if not cleaned:
        return ""
    lower = cleaned.lower()
    if lower.startswith("set-cookie:"):
        cleaned = cleaned[11:].strip()
    elif lower.startswith("cookie:"):
        cleaned = cleaned[7:].strip()
    if not cleaned:
        return ""

    if f"{SESSION_COOKIE_NAME}=" in cleaned:
        return _filter_cookie_pairs(cleaned)

    # Rails 加密密文特征（<ct>--<iv>--<tag>）且不含 session 名称前缀 -> 判定为裸值
    first_segment = cleaned.split(";", 1)[0].strip()
    if "--" in first_segment or "=" not in first_segment:
        return f"{SESSION_COOKIE_NAME}={cleaned}"

    name, value = first_segment.split("=", 1)
    # 排除 base64 尾随 `==` 被误判成 `name=value`（如 `abc123==`）
    if _COOKIE_NAME_RE.match(name.strip()) and not value.startswith("="):
        filtered = _filter_cookie_pairs(cleaned)
        return filtered or f"{SESSION_COOKIE_NAME}={cleaned}"

    return f"{SESSION_COOKIE_NAME}={cleaned}"


def build_signed_headers(
    signing_key: str,
    method: str,
    path: str,
    params: Optional[Mapping[str, Any]] = None,
    *,
    access_token: Optional[str] = None,
    cookie_header: Optional[str] = None,
    timestamp: Optional[str] = None,
    nonce: Optional[str] = None,
) -> dict[str, str]:
    """按 2DFan 官方协议生成 HMAC-SHA256 签名请求头"""
    normalized_method = method.strip().upper()
    normalized_path = path if path.startswith("/") else f"/{path}"
    ts = timestamp if timestamp is not None else str(int(time.time()))
    req_nonce = nonce if nonce is not None else "".join(secrets.choice(_NONCE_ALPHABET) for _ in range(8))

    param_str = "&".join(f"{k}={params[k]}" for k in sorted(params)) if params else ""
    payload = f"{normalized_method}\n{normalized_path}\n{ts}\n{req_nonce}\n{param_str}"
    signature = hmac.new(
        signing_key.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    headers: dict[str, str] = {
        "X-App-Id": APP_ID,
        "X-Api-Version": API_VERSION,
        "X-Timestamp": ts,
        "X-Nonce": req_nonce,
        "X-Signature": signature,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if access_token:
        headers["Access-Token"] = access_token
    if cookie_header:
        headers["Cookie"] = cookie_header
    return headers


def extract_api_message(payload: Any) -> str:
    """兼容 2DFan 非统一的 message（str / list[str]）与 error 字段"""
    if isinstance(payload, dict):
        msg = payload.get("message")
        if isinstance(msg, list):
            parts = [str(item).strip() for item in msg if str(item).strip()]
            if parts:
                return "；".join(parts)
        elif isinstance(msg, str) and msg.strip():
            return msg.strip()

        err = payload.get("error")
        if isinstance(err, str) and err.strip():
            return err.strip()
        return truncate_text(str(payload), 200)

    if isinstance(payload, str):
        return truncate_text(payload, 200)
    return ""


def _is_invalid_signature_error(status_code: int, payload: Any) -> bool:
    """判断响应是否为 403 Invalid signature（服务端偶发签名校验误报）"""
    if status_code != 403:
        return False
    text = extract_api_message(payload).lower()
    if "invalid signature" in text:
        return True
    if isinstance(payload, dict):
        combined = f"{payload.get('error', '')} {payload.get('message', '')}".lower()
        return "invalid signature" in combined
    return False


@register_service("2dfan", channel="http")
class TwoDFanHandler(BaseHttpHandler):
    """2DFan 外部 HTTP 签到处理器（支持 Cookie 直签与账密登录）"""

    points_unit = "积分"
    token_path = "/api/static/token"
    signin_path = "/api/users/sign_in"
    checkin_path = "/api/checkins"
    user_info_path_tpl = "/api/users/{user_id}"

    default_signature_retries = 1
    signature_retry_delay = 2.0

    def _get_base_url(self) -> str:
        raw = self.options.get("base_url") or self.options.get("baseurl") or DEFAULT_BASE_URL
        return str(raw).strip().rstrip("/")

    def _get_cookie(self) -> str:
        raw = self.options.get("cookie")
        if raw is None:
            return ""
        return normalize_cookie_header(str(raw))

    def _get_user_id(self) -> Optional[int]:
        raw = self.options.get("user_id")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return None
        parsed = safe_int(raw)
        if parsed is not None and parsed > 0:
            return parsed
        self.logger.warning("options.user_id 配置无效 (%r)，将跳过用户信息补查", raw)
        return None

    def _get_username(self) -> str:
        raw = self.options.get("username")
        if raw is None or str(raw).strip() == "":
            raw = self.options.get("login")
        return str(raw or "").strip()

    def _get_password(self) -> str:
        raw = self.options.get("password")
        if raw is None:
            return ""
        # 密码不执行 strip，保留首尾可能存在的合法空格字符
        return str(raw)

    def _get_signing_key(self) -> str:
        return str(self.options.get("signing_key") or "").strip()

    def _get_signature_retries(self) -> int:
        parsed = safe_int(self.options.get("signature_retries"))
        if parsed is None:
            return self.default_signature_retries
        return max(0, min(parsed, 3))

    async def _signed_request(
        self,
        base_url: str,
        method: str,
        path: str,
        signing_key: str,
        *,
        params: Optional[dict[str, Any]] = None,
        access_token: Optional[str] = None,
        cookie_header: Optional[str] = None,
        signature_retries: int = 0,
    ) -> tuple[Optional[tuple[int, Any]], Optional[str]]:
        """发送带动态签名头的 HTTP 请求，遇偶发 403 Invalid signature 时刷新签名重试"""
        url = f"{base_url}{path}"
        max_attempts = signature_retries + 1

        for attempt in range(1, max_attempts + 1):
            headers = build_signed_headers(
                signing_key,
                method,
                path,
                params,
                access_token=access_token,
                cookie_header=cookie_header,
            )
            request_kwargs: dict[str, Any] = {
                "headers": headers,
                "retry_on_status": False,
            }
            if method.upper() == "POST":
                request_kwargs["json"] = params if params is not None else {}

            try:
                response = await self.http.request(method.upper(), url, **request_kwargs)
            except httpx.TimeoutException as exc:
                self.logger.warning("2DFan 请求 %s %s 超时: %s", method.upper(), path, exc)
                return None, "timeout"
            except Exception as exc:
                self.logger.error("2DFan 请求 %s %s 异常: %s", method.upper(), path, exc)
                return None, f"网络请求异常: {exc}"

            try:
                body: Any = response.json()
            except Exception:
                body = response.text

            if _is_invalid_signature_error(response.status_code, body) and attempt < max_attempts:
                self.logger.warning(
                    "2DFan %s %s 返回偶发 403 Invalid signature，将在 %.1fs 后刷新签名重试 (%d/%d)",
                    method.upper(),
                    path,
                    self.signature_retry_delay,
                    attempt,
                    signature_retries,
                )
                if self.signature_retry_delay > 0:
                    await asyncio.sleep(self.signature_retry_delay)
                continue

            return (response.status_code, body), None

        return None, "请求未完成"

    async def _fetch_access_token(self, base_url: str, signing_key: str) -> Optional[str]:
        """按需获取临时 Access-Token（默认关闭；开启时失败静默降级）"""
        if not parse_bool(self.options.get("fetch_access_token", False), default=False):
            return None
        try:
            resp, _err = await self._signed_request(
                base_url,
                "POST",
                self.token_path,
                signing_key,
                signature_retries=0,
            )
            if resp is None:
                return None
            status_code, body = resp
            if status_code == 200 and isinstance(body, dict):
                token = str(body.get("token") or "").strip()
                return token or None
        except Exception as exc:
            self.logger.debug("获取 2DFan Access-Token 失败（已忽略）: %s", exc)
        return None

    async def _login(
        self,
        *,
        base_url: str,
        signing_key: str,
        username: str,
        password: str,
        access_token: Optional[str],
        signature_retries: int,
    ) -> tuple[Optional[int], Optional[CheckinResult]]:
        """执行账密登录，成功返回 (user_id, None)，失败返回 (None, CheckinResult)"""
        self.logger.info("[%s] 正在登录 2DFan...", self.service_name)
        login_resp, login_err = await self._signed_request(
            base_url,
            "POST",
            self.signin_path,
            signing_key,
            params={"login": username, "password": password},
            access_token=access_token,
            signature_retries=signature_retries,
        )
        if login_err == "timeout":
            return None, self.timeout_result("2DFan 登录请求超时")
        if login_resp is None:
            return None, self.error(f"2DFan 登录请求失败: {login_err}")

        login_status, login_body = login_resp
        if login_status != 200:
            return None, self._classify_login_error(login_status, login_body)
        if not isinstance(login_body, dict):
            return None, self.unknown(
                extract_api_message(login_body),
                reason="登录响应格式异常（非 JSON 对象）",
            )

        user_id = safe_int(login_body.get("id"))
        if user_id is None or user_id <= 0:
            return None, self.unknown(
                extract_api_message(login_body),
                reason="登录响应缺少有效用户 id",
            )
        return user_id, None

    async def _post_checkin_once(
        self,
        *,
        base_url: str,
        signing_key: str,
        access_token: Optional[str],
        cookie_header: Optional[str],
        signature_retries: int,
    ) -> tuple[Optional[tuple[int, Any]], Optional[CheckinResult]]:
        """发起单次签到请求，将超时/网络异常统一转为 CheckinResult"""
        ci_resp, ci_err = await self._signed_request(
            base_url,
            "POST",
            self.checkin_path,
            signing_key,
            access_token=access_token,
            cookie_header=cookie_header,
            signature_retries=signature_retries,
        )
        if ci_err == "timeout":
            return None, self.timeout_result("2DFan 签到请求超时")
        if ci_resp is None:
            return None, self.error(f"2DFan 签到请求失败: {ci_err}")
        return ci_resp, None

    async def _login_and_checkin(
        self,
        *,
        base_url: str,
        signing_key: str,
        username: str,
        password: str,
        access_token: Optional[str],
        signature_retries: int,
    ) -> tuple[Optional[int], CheckinResult]:
        """执行登录 + 签到组合流程，返回 (user_id, CheckinResult)"""
        self.http.clear_domain_cookies(base_url)
        user_id, login_fail = await self._login(
            base_url=base_url,
            signing_key=signing_key,
            username=username,
            password=password,
            access_token=access_token,
            signature_retries=signature_retries,
        )
        if login_fail is not None:
            return None, login_fail

        self.logger.info("[%s] 登录成功，正在执行签到...", self.service_name)
        ci_resp, transport_fail = await self._post_checkin_once(
            base_url=base_url,
            signing_key=signing_key,
            access_token=access_token,
            cookie_header=None,
            signature_retries=signature_retries,
        )
        if transport_fail is not None:
            return user_id, transport_fail
        assert ci_resp is not None
        return user_id, self._classify_checkin_response(ci_resp[0], ci_resp[1], used_static_cookie=False)

    async def _enrich_user_info(
        self,
        result: CheckinResult,
        *,
        base_url: str,
        signing_key: str,
        user_id: int,
        access_token: Optional[str],
        cookie_header: Optional[str],
        signature_retries: int,
    ) -> CheckinResult:
        """签到成功后补查 /api/users/{id} 补全总积分与真实连续/累计签到统计"""
        if not parse_bool(self.options.get("enrich_info", True), default=True):
            return result

        path = self.user_info_path_tpl.format(user_id=user_id)
        try:
            resp, err = await self._signed_request(
                base_url,
                "GET",
                path,
                signing_key,
                access_token=access_token,
                cookie_header=cookie_header,
                signature_retries=signature_retries,
            )
            if resp is None:
                self.logger.warning("补查 2DFan 用户信息失败（已静默降级）: %s", err)
                return result

            status_code, body = resp
            if status_code != 200 or not isinstance(body, dict):
                self.logger.warning("补查 2DFan 用户信息返回非预期响应 HTTP %s（已静默降级）", status_code)
                return result

            self._apply_user_info(result, body)
        except Exception as exc:
            self.logger.warning("补查 2DFan 用户信息异常（已静默降级）: %s", exc)

        return result

    def _apply_user_info(self, result: CheckinResult, body: dict[str, Any]) -> None:
        """将用户信息 JSON 写入结果对象并记录日志"""
        enriched: list[str] = []
        total_points = safe_int(body.get("points"))
        if total_points is not None:
            result.total_points = total_points
            enriched.append(f"总积分={total_points}")

        serial = safe_int(body.get("serial_checkins"))
        if serial is not None and serial > 0:
            result.extra_info["连续签到"] = f"{serial}天"
            enriched.append(f"连续签到={serial}天")

        total_count = safe_int(body.get("checkins_count"))
        if total_count is not None and total_count > 0:
            result.extra_info["累计签到"] = f"{total_count}次"
            enriched.append(f"累计签到={total_count}次")

        grade = str(body.get("grade_i18n") or "").strip()
        if grade:
            result.extra_info["等级"] = grade
            enriched.append(f"等级={grade}")

        if enriched:
            self.logger.info("已补全 2DFan 用户信息: %s", ", ".join(enriched))

    def _classify_login_error(self, status_code: int, body: Any) -> CheckinResult:
        """分类登录接口的非成功响应"""
        msg = extract_api_message(body)
        if status_code == 422:
            return self.failed(message=msg, error=f"登录失败: {msg or '账号或密码错误'}")
        if status_code == 403:
            return self.failed(
                message=msg,
                error=f"登录签名校验失败（请检查 options.signing_key 或本机时钟）: {msg or 'HTTP 403'}",
            )
        if status_code == 401:
            return self.failed(message=msg, error=f"登录鉴权失败: {msg or 'HTTP 401'}")
        if status_code >= 500:
            return self.error(f"登录接口服务端异常 (HTTP {status_code})", message=msg)
        return self.unknown(msg, reason=f"登录返回无法识别的响应 (HTTP {status_code})")

    def _classify_checkin_response(
        self,
        status_code: int,
        body: Any,
        *,
        used_static_cookie: bool = False,
    ) -> CheckinResult:
        """分类签到接口响应，严格区分首次成功、重复签到、失败与未知结构"""
        if status_code == 200:
            if not isinstance(body, dict) or "points" not in body:
                return self.unknown(extract_api_message(body), reason="签到响应缺少 points 字段或格式异常")

            points = safe_int(body.get("points"))
            if points is None or points < 0:
                return self.unknown(extract_api_message(body), reason=f"签到响应 points 值非法: {body.get('points')!r}")

            if points > 0:
                extra: dict[str, str] = {}
                serial = safe_int(body.get("serial_checkins"))
                if serial is not None and serial > 0:
                    extra["连续签到"] = f"{serial}天"
                count = safe_int(body.get("checkins_count"))
                if count is not None and count > 0:
                    extra["累计签到"] = f"{count}次"

                summary = f"签到成功，获得 +{points} {self.points_unit}"
                self.logger.info("[%s] %s", self.service_name, summary)
                return self.success(message=summary, points_earned=points, extra_info=extra or None)

            # points == 0 代表今日已签过，响应中的 serial_checkins/checkins_count 均为 0 不可采信
            self.logger.info("[%s] 今日已签到 (points=0)", self.service_name)
            return self.already_signed(message="今日已签到（重复签到返回 points=0）")

        msg = extract_api_message(body)
        if status_code == 401:
            if used_static_cookie:
                return self.failed(
                    message=msg,
                    error=f"Cookie 已失效，请重新获取并更新 options.cookie: {msg or 'HTTP 401'}",
                )
            return self.failed(message=msg, error=f"登录会话失效或未登录: {msg or 'HTTP 401'}")
        if status_code == 403:
            return self.failed(
                message=msg,
                error=f"签到签名校验失败（请检查 options.signing_key 或本机时钟）: {msg or 'HTTP 403'}",
            )
        if status_code >= 500:
            return self.error(f"签到接口服务端异常 (HTTP {status_code})", message=msg)
        if status_code in (400, 422) and msg:
            return self.failed(message=msg, error=msg)
        return self.unknown(msg, reason=f"签到返回无法识别的响应 (HTTP {status_code})")

    async def checkin(self) -> CheckinResult:
        base_url = self._get_base_url()
        if not is_valid_http_url(base_url):
            return self.error("缺少或非法的 options.base_url 配置")

        signing_key = self._get_signing_key()
        if not signing_key:
            return self.error("缺少 options.signing_key 配置")

        cookie_header = self._get_cookie()
        username = self._get_username()
        password = self._get_password()
        has_credentials = bool(username and password)
        if not cookie_header and not has_credentials:
            return self.error("缺少认证配置：请提供 options.cookie，或同时提供 options.username 与 options.password")

        user_id = self._get_user_id()
        signature_retries = self._get_signature_retries()

        # 每次执行前后清理同域 Cookie，避免多账号共享连接池时发生会话串用
        self.http.clear_domain_cookies(base_url)
        try:
            access_token = await self._fetch_access_token(base_url, signing_key)
            active_cookie: Optional[str] = None

            if cookie_header:
                active_cookie = cookie_header
                self.logger.info("[%s] 使用配置 Cookie 直接执行签到...", self.service_name)
                ci_resp, transport_fail = await self._post_checkin_once(
                    base_url=base_url,
                    signing_key=signing_key,
                    access_token=access_token,
                    cookie_header=active_cookie,
                    signature_retries=signature_retries,
                )
                if transport_fail is not None:
                    return transport_fail
                assert ci_resp is not None

                if ci_resp[0] == 401 and has_credentials:
                    self.logger.warning("[%s] 配置的 Cookie 已失效 (HTTP 401)，自动回退账密登录...", self.service_name)
                    active_cookie = None
                    user_id, result = await self._login_and_checkin(
                        base_url=base_url,
                        signing_key=signing_key,
                        username=username,
                        password=password,
                        access_token=access_token,
                        signature_retries=signature_retries,
                    )
                    if result.is_success:
                        result.extra_info["提示"] = "Cookie已失效(已账密回退)"
                else:
                    result = self._classify_checkin_response(ci_resp[0], ci_resp[1], used_static_cookie=True)
            else:
                user_id, result = await self._login_and_checkin(
                    base_url=base_url,
                    signing_key=signing_key,
                    username=username,
                    password=password,
                    access_token=access_token,
                    signature_retries=signature_retries,
                )

            if result.is_success and user_id is not None:
                if active_cookie is not None:
                    # 清理签到响应顺带回写的 Set-Cookie，统一由显式 Cookie 头传递
                    self.http.clear_domain_cookies(base_url)
                result = await self._enrich_user_info(
                    result,
                    base_url=base_url,
                    signing_key=signing_key,
                    user_id=user_id,
                    access_token=access_token,
                    cookie_header=active_cookie,
                    signature_retries=signature_retries,
                )

            return result
        finally:
            self.http.clear_domain_cookies(base_url)
