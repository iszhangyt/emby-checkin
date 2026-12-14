"""
Lanerc 外部 HTTP 签到服务

交互模式：独立外部 HTTP API 签到（BaseHttpHandler，不依赖 Telegram 账号）
详细文档：doc/lanerc.md

流程：
1. 配置项仅需 `options.baseurl` 与 `options.authorization`；
2. 每日最多可签到 3 次，每次成功获得 5 金币（满额共 15 金币），相邻两次之间固定间隔 40 秒；
3. 接口请求为 `POST {baseurl}/app/user/coins`（不带 `?sign` 参数，请求体 `{}`，禁用状态码重试）；
4. 状态判定：
   - 成功：HTTP 200 且 `code == 201`（兼容 `200`）；
   - 今日已达上限：`code == 400` 且 `msg` 提示今日已完成任务（第 1 次即命中判 `ALREADY_SIGNED`，
     若本次已先成功若干次再触达上限则判 `SUCCESS` 并汇总本次获得金币）；
   - 认证失败：HTTP 401/403 或 `code == 401`（如 `无权限`），立即终止不再等待后续轮次；
   - 遇到超时、网络异常、5xx 或未知结构时立即终止并如实上报，绝不兜底假成功。
"""
import asyncio
from typing import Any, Optional

import httpx

from ...core.matcher import matches_any, truncate_text
from ...core.registry import register_service
from ...core.result import CheckinResult, CheckinStatus
from ...core.utils import is_valid_http_url, safe_int
from ...flows.base import BaseHttpHandler


@register_service("lanerc", channel="http")
class LanercHandler(BaseHttpHandler):
    """Lanerc 外部 HTTP 签到处理器"""

    points_unit = "金币"
    endpoint = "/app/user/coins"
    daily_max_times = 3
    coins_per_checkin = 5
    request_interval = 40.0
    user_agent = "Dart/3.9 (dart:io)"

    limit_reached_patterns = (
        r"今天已完成\d*次任务",
        r"已完成.*任务",
        r"明天再来",
        r"次数.*上限",
        r"今[日天]已(?:经)?签到",
    )
    auth_error_patterns = (
        r"无权限",
        r"未登录",
        r"认证失败",
        r"登录(?:已)?过期",
        r"(?i)token.*(?:无效|过期|失效)",
    )

    def _get_baseurl(self) -> str:
        raw = self.options.get("baseurl")
        if not raw:
            raw = self.options.get("base_url")
        return str(raw or "").strip().rstrip("/")

    def _get_authorization(self) -> str:
        return str(self.options.get("authorization") or "").strip()

    def _get_max_times(self) -> int:
        parsed = safe_int(self.options.get("max_times"))
        if parsed is None or parsed <= 0:
            return self.daily_max_times
        return parsed

    def _get_interval(self) -> float:
        raw = self.options.get("interval")
        if raw is None or isinstance(raw, bool):
            return self.request_interval
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return self.request_interval

    def _build_headers(self, authorization: str) -> dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Content-Type": "application/json; charset=utf-8",
            "Accept-Encoding": "gzip",
            "Authorization": authorization,
        }

    async def checkin(self) -> CheckinResult:
        baseurl = self._get_baseurl()
        if not is_valid_http_url(baseurl):
            return self.error("缺少或非法的 options.baseurl 配置")

        authorization = self._get_authorization()
        if not authorization:
            return self.error("缺少 options.authorization 配置")

        url = f"{baseurl}{self.endpoint}"
        headers = self._build_headers(authorization)
        max_times = self._get_max_times()
        interval = self._get_interval()

        succeeded = 0
        last_msg = ""

        # 多账号共享连接池时定向清理同域 Cookie，避免网关下发的会话 Cookie 跨账号串用
        self.http.clear_domain_cookies(baseurl)
        try:
            for attempt in range(1, max_times + 1):
                self.logger.info("Lanerc 发起第 %d/%d 次签到请求...", attempt, max_times)
                resp, err_kind = await self._post_checkin(url, headers)

                if err_kind == "timeout":
                    return self._build_interrupted_result(
                        CheckinStatus.TIMEOUT,
                        succeeded=succeeded,
                        max_times=max_times,
                        error=f"第 {attempt}/{max_times} 次签到请求超时",
                        message=last_msg,
                    )

                if resp is None:
                    return self._build_interrupted_result(
                        CheckinStatus.ERROR,
                        succeeded=succeeded,
                        max_times=max_times,
                        error=err_kind or f"第 {attempt}/{max_times} 次签到请求失败",
                        message=last_msg,
                    )

                status_code, payload = resp
                outcome_kind, detail_msg = self._classify_response(status_code, payload)
                if detail_msg:
                    last_msg = detail_msg

                if outcome_kind == "success":
                    succeeded += 1
                    self.logger.info(
                        "Lanerc 第 %d/%d 次签到成功 (+%d %s)",
                        attempt,
                        max_times,
                        self.coins_per_checkin,
                        self.points_unit,
                    )
                    # 仅在还需要继续下一次请求时等待间隔，最后一次不空等
                    if attempt < max_times and interval > 0:
                        self.logger.info("等待 %.0f 秒后执行下一次 Lanerc 签到...", interval)
                        await asyncio.sleep(interval)
                    continue

                if outcome_kind == "limit_reached":
                    if succeeded > 0:
                        earned = succeeded * self.coins_per_checkin
                        self.logger.info(
                            "Lanerc 本次补签 %d 次 (+%d %s)，今日已达 %d 次上限",
                            succeeded,
                            earned,
                            self.points_unit,
                            max_times,
                        )
                        return self.success(
                            message=f"本次补签 {succeeded} 次，今日已达上限（{detail_msg}）",
                            points_earned=earned,
                            extra_info={"进度": f"本次+{succeeded}次(今日已满{max_times}次)"},
                        )
                    self.logger.info("Lanerc 今日签到次数已达上限: %s", detail_msg)
                    return self.already_signed(
                        message=detail_msg or f"今日已完成 {max_times} 次签到",
                        extra_info={"进度": f"今日已满{max_times}次"},
                    )

                if outcome_kind == "auth_failed":
                    return self._build_interrupted_result(
                        CheckinStatus.FAILED,
                        succeeded=succeeded,
                        max_times=max_times,
                        error=f"认证失败: {detail_msg or '无权限'}",
                        message=detail_msg,
                    )

                if outcome_kind == "failed":
                    return self._build_interrupted_result(
                        CheckinStatus.FAILED,
                        succeeded=succeeded,
                        max_times=max_times,
                        error=detail_msg or f"第 {attempt}/{max_times} 次签到失败",
                        message=detail_msg,
                    )

                if outcome_kind == "server_error":
                    return self._build_interrupted_result(
                        CheckinStatus.ERROR,
                        succeeded=succeeded,
                        max_times=max_times,
                        error=f"服务端异常 (HTTP {status_code})",
                        message=detail_msg,
                    )

                return self._build_interrupted_result(
                    CheckinStatus.UNKNOWN,
                    succeeded=succeeded,
                    max_times=max_times,
                    error=f"第 {attempt}/{max_times} 次签到返回无法识别的响应 (HTTP {status_code})",
                    message=detail_msg,
                )
        finally:
            self.http.clear_domain_cookies(baseurl)

        total_earned = succeeded * self.coins_per_checkin
        self.logger.info(
            "Lanerc 全部 %d/%d 次签到完成，共获得 %d %s",
            succeeded,
            max_times,
            total_earned,
            self.points_unit,
        )
        return self.success(
            message=f"本次完成 {succeeded}/{max_times} 次签到，共获得 {total_earned} {self.points_unit}",
            points_earned=total_earned,
            extra_info={"进度": f"{succeeded}/{max_times}次"},
        )

    async def _post_checkin(
        self,
        url: str,
        headers: dict[str, str],
    ) -> tuple[Optional[tuple[int, Any]], Optional[str]]:
        """发送单次签到 POST 请求（禁用状态码自动重试以防重复提交）"""
        try:
            response = await self.http.post(
                url,
                headers=headers,
                json={},
                retry_on_status=False,
            )
        except httpx.TimeoutException as exc:
            self.logger.warning("Lanerc 签到请求超时: %s", exc)
            return None, "timeout"
        except Exception as exc:
            self.logger.error("Lanerc 签到请求异常: %s", exc)
            return None, f"网络请求异常: {exc}"

        try:
            body: Any = response.json()
        except Exception:
            body = response.text
        return (response.status_code, body), None

    def _classify_response(self, status_code: int, payload: Any) -> tuple[str, str]:
        """将单次 HTTP 响应归类为明确的业务事件类型"""
        if isinstance(payload, dict):
            biz_code = safe_int(payload.get("code"))
            msg = str(payload.get("msg") or payload.get("message") or "").strip()

            if status_code in (401, 403) or biz_code in (401, 403) or matches_any(msg, self.auth_error_patterns):
                return "auth_failed", msg or f"HTTP {status_code}"

            if matches_any(msg, self.limit_reached_patterns):
                return "limit_reached", msg

            if status_code == 200 and biz_code in (200, 201):
                return "success", msg or "Success"

            if biz_code is not None and biz_code >= 500:
                return "server_error", msg or truncate_text(str(payload), 200)

            if msg:
                return "failed", msg

            if status_code >= 500:
                return "server_error", truncate_text(str(payload), 200)

            return "unknown", truncate_text(str(payload), 200)

        snippet = truncate_text(str(payload), 200) if payload else ""
        if status_code in (401, 403):
            return "auth_failed", snippet or f"HTTP {status_code}"
        if status_code >= 500:
            return "server_error", snippet
        return "unknown", snippet

    def _build_interrupted_result(
        self,
        status: CheckinStatus,
        *,
        succeeded: int,
        max_times: int,
        error: str,
        message: str = "",
    ) -> CheckinResult:
        """构建中途失败/超时/异常结果，若此前已有部分成功则保留已获金币与进度"""
        earned = succeeded * self.coins_per_checkin if succeeded > 0 else None
        extra = (
            {"进度": f"{succeeded}/{max_times}次(+{earned}{self.points_unit})"}
            if succeeded > 0
            else None
        )
        return self.make_result(
            status,
            message=message,
            points_earned=earned,
            extra_info=extra,
            error=error,
        )
