"""
Nebula Emby（星云）签到服务

交互模式：Telegram Mini App 认证 + HTTP API 型（MiniAppApiFlow）
机器人：@Nebula_Account_bot
详细流程文档：doc/nebula.md

流程（已通过重构版前后端全链路实测确认）：
1. 通过 RequestWebView（Bot Menu Button）静默获取 tgWebAppData（initData）；
2. 调用 GET /api/v1/tg/info 检查本周期签到状态、牛币余额与账号保号/到期信息
   （服务端时间戳按 UTC 返回，未签到时 next_check_in 为 RFC3339Nano 当前时刻，
   签到后固定推进至次日 UTC 00:00 / 北京时间 08:00）；
3. 若未签到，先可选核验 GET /api/v1/guest/config 中的 enable_checkin 全站开关，
   再调用 POST /api/v1/tg/checkin 执行签到（禁用状态码自动重试，防止重复提交）；
4. 签到成功后刷新 GET /api/v1/tg/info 更新最新牛币余额、下次签到时间与账号状态
   （刷新失败静默降级，绝不影响主签到成功结果；Bot 不推送私聊消息，无需标已读）。
"""
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

from ...core.matcher import truncate_text
from ...core.registry import register_service
from ...core.result import CheckinResult
from ...flows.miniapp_api import MiniAppApiFlow

# 匹配无时区后缀的 YYYY-MM-DD HH:MM[:SS] 字符串（对齐官方前端默认按 UTC 解析）
_NAIVE_DATETIME_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?$"
)
# 规范化 Go RFC3339Nano 任意位数小数秒（例如 .44685272Z），兼容 Python 3.10 fromisoformat
_ISO_FRACTION_RE = re.compile(r"(\.\d+)(?=(?:[zZ]|[+-]\d{2}:\d{2})?$)")
# 降级按 next_check_in 判定已签时的时钟漂移容差（防止未签到返回服务器当前时刻导致本地时钟慢几秒误判）
_CLOCK_SKEW_TOLERANCE = timedelta(seconds=5)
# 无信息量的通用成功占位词（当 HTTP 200 但业务 code 非 200 时，不应将其当成明确错误文案）
_GENERIC_OK_MESSAGES = frozenset({"ok", "success", "succeeded"})
# 序列化未知响应或日志时必须脱敏的敏感字段名
_SENSITIVE_KEYS = frozenset({
    "password",
    "telegram_id",
    "emby_id",
    "last_play_history",
    "token",
    "init_data",
    "initdata",
    "secret",
})


@register_service("nebula", channel="telegram")
class NebulaHandler(MiniAppApiFlow):
    """Nebula Emby 签到处理器"""

    points_unit = "牛币"
    web_app_url = "https://web.nebula-media.org"
    api_base = "https://web.nebula-media.org"
    info_endpoint = "/api/v1/tg/info"
    checkin_endpoint = "/api/v1/tg/checkin"
    guest_config_endpoint = "/api/v1/guest/config"
    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        # 允许通过 options 覆盖基址，便于未来站点迁移域名时免改代码
        custom_web_app = str(self.options.get("web_app_url") or "").strip().rstrip("/")
        has_custom_web_app = _is_valid_http_url(custom_web_app)
        if has_custom_web_app:
            self.web_app_url = custom_web_app
            inferred_api_base = _extract_origin(custom_web_app)
            if inferred_api_base:
                self.api_base = inferred_api_base

        custom_api_base = str(self.options.get("api_base") or "").strip().rstrip("/")
        if _is_valid_http_url(custom_api_base):
            # 兼容用户误将 /api/v1 拼入 api_base，避免与 endpoint 拼出重复路径
            if custom_api_base.endswith("/api/v1"):
                custom_api_base = custom_api_base[: -len("/api/v1")]
            self.api_base = custom_api_base
            # 若仅覆盖 api_base 未显式指定 web_app_url，同步 Origin 与 RequestWebView 目标地址
            if not has_custom_web_app:
                inferred_origin = _extract_origin(custom_api_base)
                if inferred_origin:
                    self.web_app_url = inferred_origin

    def _build_headers(
        self,
        init_data: Optional[str] = None,
        *,
        is_post: bool = False,
    ) -> dict[str, str]:
        origin = _extract_origin(self.web_app_url) or self.web_app_url
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Referer": f"{self.web_app_url}/",
            "Origin": origin,
            "User-Agent": self.user_agent,
        }
        if init_data:
            headers["X-InitData"] = init_data
        if is_post:
            headers["Content-Length"] = "0"
        return headers

    async def checkin_with_init_data(self, init_data: str) -> CheckinResult:
        enrich_info = _parse_bool(self.options.get("enrich_info", True), default=True)
        check_guest_config = _parse_bool(
            self.options.get("check_guest_config", True),
            default=True,
        )

        # 1. 查询用户信息与本周期签到状态
        self.logger.info("正在查询 Nebula 账号状态与签到信息...")
        info, info_err = await self._fetch_user_info(init_data)
        if info is None:
            return info_err or self.error("无法获取 Nebula 用户信息")

        balance = _safe_int(info.get("balance"))
        if _is_already_checked_in(info):
            extra = _build_extra_info(info, include_next_checkin=True, enrich_info=enrich_info)
            next_text = extra.get("下次签到")
            msg = f"今日已签到，下次签到时间: {next_text}" if next_text else "今日已签到"
            self.logger.info("Nebula 本周期已签到，当前牛币: %s", balance)
            return self.already_signed(message=msg, total_points=balance, extra_info=extra)

        # 2. 可选检查全站签到开关（只读不重试，失败静默跳过，避免未开放时盲发 POST）
        if check_guest_config:
            checkin_enabled = await self._is_checkin_enabled()
            if checkin_enabled is False:
                self.logger.warning("Nebula 全站配置显示当前未开放签到 (enable_checkin=false)")
                return self.failed(message="站点暂未开放签到", error="站点暂未开放签到")

        # 3. 执行签到（禁用状态码自动重试，避免重复提交或将业务 500 反复重试触发 429）
        self.logger.info("当前牛币余额: %s，正在提交 Nebula 签到...", balance)
        resp, err_kind = await self._api_request(
            "POST",
            self.checkin_endpoint,
            init_data=init_data,
            retry_on_status=False,
        )
        if err_kind == "timeout":
            return self.timeout_result("提交 Nebula 签到请求超时")
        if resp is None:
            return self.error(err_kind or "Nebula 签到请求失败")

        status_code, payload = resp
        if status_code == 429:
            return self.failed(
                message="请求达到频率限制，请稍后重试",
                error="请求触发频率限制 (HTTP 429)",
            )

        # 4. 判定签到结果
        if status_code == 200 and isinstance(payload, dict) and payload.get("code") == 200:
            data = payload.get("data")
            coin = _safe_int(data.get("coin")) if isinstance(data, dict) else None
            if coin is None or coin < 0:
                return self.unknown(
                    _sanitize_payload_snippet(payload),
                    reason="Nebula 签到响应缺少合法奖励牛币字段",
                )

            # 签到成功后低成本刷新最新余额与下次签到时间（刷新失败静默降级，不覆盖成功状态）
            refreshed = await self._try_refresh_user_info(init_data)
            if refreshed is not None:
                new_balance = _safe_int(refreshed.get("balance"))
                extra = _build_extra_info(
                    refreshed,
                    include_next_checkin=True,
                    enrich_info=enrich_info,
                )
            else:
                # 刷新失败时不误用签到前旧余额，仅保留账号到期/冻结等非实时变化状态
                new_balance = None
                extra = _build_extra_info(
                    info,
                    include_next_checkin=False,
                    enrich_info=enrich_info,
                )

            self.logger.info("Nebula 签到成功! 获得 %s 牛币，当前余额: %s", coin, new_balance)
            return self.success(
                message=f"签到成功 (+{coin} {self.points_unit})",
                points_earned=coin,
                total_points=new_balance,
                extra_info=extra,
            )

        error_msg = _extract_api_message(payload)

        # 重复签到时重构版后端仍返回 HTTP 500 + {"code": 500, "message": "Failed to check in"}
        # 二次核验 /api/v1/tg/info，避免把真正的服务端故障误判为已签到
        if "Failed to check in" in error_msg or status_code == 500:
            rechecked = await self._try_refresh_user_info(init_data)
            if rechecked is not None and _is_already_checked_in(rechecked):
                extra = _build_extra_info(
                    rechecked,
                    include_next_checkin=True,
                    enrich_info=enrich_info,
                )
                next_text = extra.get("下次签到")
                msg = f"今日已签到，下次签到时间: {next_text}" if next_text else "今日已签到"
                return self.already_signed(
                    message=msg,
                    total_points=_safe_int(rechecked.get("balance")),
                    extra_info=extra,
                )

        if _is_meaningful_error_message(error_msg):
            return self.failed(message=error_msg, error=error_msg)
        if status_code >= 500:
            return self.error(
                f"Nebula 签到服务端异常: HTTP {status_code}",
                message=_sanitize_payload_snippet(payload),
            )
        return self.unknown(
            _sanitize_payload_snippet(payload),
            reason=f"Nebula 签到接口返回无法识别的响应 (HTTP {status_code})",
        )

    async def _fetch_user_info(
        self,
        init_data: str,
        *,
        retry_on_status: bool = True,
    ) -> tuple[Optional[dict[str, Any]], Optional[CheckinResult]]:
        """获取用户信息并精确归类超时、限流、认证失败与未知结构"""
        resp, err_kind = await self._api_request(
            "GET",
            self.info_endpoint,
            init_data=init_data,
            retry_on_status=retry_on_status,
        )
        if err_kind == "timeout":
            return None, self.timeout_result("查询 Nebula 用户信息超时")
        if resp is None:
            return None, self.error(err_kind or "获取 Nebula 用户信息失败")

        status_code, payload = resp
        if status_code == 429:
            return None, self.failed(
                message="请求达到频率限制，请稍后重试",
                error="查询用户信息触发频率限制 (HTTP 429)",
            )

        api_msg = _extract_api_message(payload)
        if status_code in (400, 401, 403):
            detail = api_msg or f"HTTP {status_code}"
            return None, self.failed(
                message=detail,
                error=f"Nebula 认证或账号校验失败: {detail}",
            )

        if status_code != 200:
            return None, self.error(
                f"获取 Nebula 用户信息失败: HTTP {status_code}",
                message=api_msg or _sanitize_payload_snippet(payload),
            )

        if not isinstance(payload, dict):
            return None, self.unknown(
                _sanitize_payload_snippet(payload),
                reason="Nebula 用户信息响应非 JSON 对象",
            )

        if payload.get("code") != 200:
            if _is_meaningful_error_message(api_msg):
                return None, self.failed(message=api_msg, error=api_msg)
            return None, self.unknown(
                _sanitize_payload_snippet(payload),
                reason="Nebula 用户信息返回非预期业务码",
            )

        data = payload.get("data")
        if not isinstance(data, dict):
            return None, self.unknown(
                _sanitize_payload_snippet(payload),
                reason="Nebula 用户信息缺少 data 对象",
            )

        return data, None

    async def _try_refresh_user_info(self, init_data: str) -> Optional[dict[str, Any]]:
        """签到后或二次核验时的容错只读查询（单次不重试，异常或非 200 均静默降级返回 None）"""
        try:
            info, info_err = await self._fetch_user_info(init_data, retry_on_status=False)
            if info is None and info_err is not None:
                self.logger.warning(
                    "刷新 Nebula 用户信息失败（已静默降级）: %s",
                    info_err.error or info_err.message,
                )
            return info
        except Exception as exc:
            self.logger.warning("刷新 Nebula 用户信息异常（已静默降级）: %s", exc)
            return None

    async def _is_checkin_enabled(self) -> Optional[bool]:
        """查询全站访客配置中的 enable_checkin 开关（单次非阻塞预检，异常返回 None 视为不拦截）"""
        resp, err_kind = await self._api_request(
            "GET",
            self.guest_config_endpoint,
            init_data=None,
            retry_on_status=False,
        )
        if err_kind or resp is None:
            self.logger.debug("查询 Nebula 全站配置失败（跳过预检）: %s", err_kind)
            return None

        status_code, payload = resp
        if status_code != 200 or not isinstance(payload, dict) or payload.get("code") != 200:
            return None

        data = payload.get("data")
        if not isinstance(data, dict) or "enable_checkin" not in data:
            return None

        return _parse_bool(data.get("enable_checkin"), default=True)

    async def _api_request(
        self,
        method: str,
        endpoint: str,
        *,
        init_data: Optional[str],
        retry_on_status: bool = True,
    ) -> tuple[Optional[tuple[int, Any]], Optional[str]]:
        """统一执行 HTTP 请求并区分超时与其他网络异常"""
        url = f"{self.api_base}{endpoint}"
        headers = self._build_headers(init_data, is_post=(method.upper() == "POST"))
        try:
            response = await self.http.request(
                method.upper(),
                url,
                headers=headers,
                retry_on_status=retry_on_status,
            )
        except httpx.TimeoutException as exc:
            self.logger.warning("Nebula %s %s 请求超时: %s", method, endpoint, exc)
            return None, "timeout"
        except Exception as exc:
            self.logger.error("Nebula %s %s 请求异常: %s", method, endpoint, exc)
            return None, f"请求 Nebula 接口异常: {exc}"

        try:
            body: Any = response.json()
        except Exception:
            body = response.text
        return (response.status_code, body), None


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


def _parse_bool(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    return default


def _extract_api_message(payload: Any) -> str:
    if isinstance(payload, dict):
        msg = payload.get("message")
        if msg is not None:
            return str(msg).strip()
    return ""


def _is_meaningful_error_message(message: str) -> bool:
    """判断 message 是否为有意义的错误文案（过滤空串与通用 Success/OK 占位词）"""
    cleaned = message.strip()
    return bool(cleaned) and cleaned.lower() not in _GENERIC_OK_MESSAGES


def _redact_sensitive(obj: Any) -> Any:
    """递归脱敏响应体中的账号凭据、ID 与观影历史，防止误写入日志或错误摘要"""
    if isinstance(obj, dict):
        return {
            key: "***" if str(key).lower() in _SENSITIVE_KEYS else _redact_sensitive(val)
            for key, val in obj.items()
        }
    if isinstance(obj, list):
        return [_redact_sensitive(item) for item in obj]
    return obj


def _sanitize_payload_snippet(payload: Any, max_len: int = 200) -> str:
    """生成安全脱敏并截断的响应摘要"""
    return truncate_text(str(_redact_sensitive(payload)), max_len)


def _parse_utc_datetime(raw: Any) -> Optional[datetime]:
    """解析 Nebula 后端返回的 UTC 时间字符串（兼容 Go RFC3339Nano 纳秒精度、Z 后缀与无时区 UTC 串）"""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None

    # 将 1~9 位小数秒统一截断/补齐为 6 位微秒，确保 Python 3.10+ 全版本稳定解析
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
        pass

    matched = _NAIVE_DATETIME_RE.match(text)
    if matched:
        year, month, day, hour, minute, second = matched.groups()
        try:
            return datetime(
                int(year),
                int(month),
                int(day),
                int(hour),
                int(minute),
                int(second or 0),
                tzinfo=timezone.utc,
            )
        except ValueError:
            return None
    return None


def _format_local_datetime(raw: Any) -> str:
    """将 UTC 时间字符串转为当前运行环境本地时间（YYYY-MM-DD HH:MM）"""
    dt = _parse_utc_datetime(raw)
    if dt is not None:
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    return str(raw).strip() if raw else ""


def _is_already_checked_in(
    info: dict[str, Any],
    *,
    now_utc: Optional[datetime] = None,
) -> bool:
    """综合 has_check_in 与 next_check_in 判定本周期是否已签到"""
    flag = info.get("has_check_in")
    if isinstance(flag, bool):
        return flag

    next_dt = _parse_utc_datetime(info.get("next_check_in"))
    if next_dt is None:
        return False
    current = now_utc or datetime.now(timezone.utc)
    return next_dt > (current + _CLOCK_SKEW_TOLERANCE)


def _format_expire_label(expire_raw: Any, current_utc: datetime) -> str:
    expire_dt = _parse_utc_datetime(expire_raw)
    if expire_dt is not None and expire_dt <= current_utc:
        return "已过期"
    return _format_local_datetime(expire_raw)


def _build_extra_info(
    info: dict[str, Any],
    *,
    include_next_checkin: bool,
    enrich_info: bool,
    now_utc: Optional[datetime] = None,
) -> dict[str, str]:
    """从 /api/v1/tg/info 提炼脱敏后的结构化通知字段（绝不包含敏感凭据或观影历史）"""
    extra: dict[str, str] = {}
    current = now_utc or datetime.now(timezone.utc)

    if include_next_checkin:
        next_formatted = _format_local_datetime(info.get("next_check_in"))
        if next_formatted:
            extra["下次签到"] = next_formatted

    if not enrich_info:
        return extra

    has_plan_present = "has_plan" in info
    has_emby_present = "has_emby_account" in info
    has_plan = bool(info.get("has_plan"))
    has_emby = bool(info.get("has_emby_account"))
    can_recover = bool(info.get("can_recover_emby"))
    expire_raw = info.get("expire_time")

    if has_plan_present or has_emby_present:
        if not has_plan and not has_emby:
            extra["Emby"] = "尚未启用"
        elif not has_plan and has_emby:
            extra["到期"] = "已过期(7天内可恢复)" if can_recover else "已过期(待清理)"
        elif not expire_raw:
            extra["到期"] = "永不过期"
        else:
            extra["到期"] = _format_expire_label(expire_raw, current)
    elif expire_raw:
        extra["到期"] = _format_expire_label(expire_raw, current)

    if info.get("disabled") is True:
        extra["状态"] = "已冻结"

    return extra
