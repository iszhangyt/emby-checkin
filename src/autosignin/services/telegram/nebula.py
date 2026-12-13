"""
Nebula Emby 签到服务

交互模式：Telegram Mini App 认证 + HTTP API 型（MiniAppApiFlow）
机器人：@Nebula_Account_bot
流程：
1. 通过 RequestWebView 获取 tgWebAppData（initData）；
2. 调用 GET /api/v1/tg/info 检查今日签到状态与余额；
3. 未签到则调用 POST /api/v1/tg/checkin 执行签到并回查最新余额。
"""
from typing import Any, Optional

from ...core.registry import register_service
from ...core.result import CheckinResult
from ...flows.miniapp_api import MiniAppApiFlow


@register_service("nebula", channel="telegram")
class NebulaHandler(MiniAppApiFlow):
    """Nebula Emby 签到处理器"""

    points_unit = "牛币"
    web_app_url = "https://web.nebula-media.org"
    api_base = "https://web.nebula-media.org"
    info_endpoint = "/api/v1/tg/info"
    checkin_endpoint = "/api/v1/tg/checkin"

    def _build_headers(self, init_data: str, *, is_post: bool = False) -> dict[str, str]:
        headers = {
            "X-Initdata": init_data,
            "Accept": "application/json",
            "Referer": f"{self.web_app_url}/",
            "Origin": self.web_app_url,
        }
        if is_post:
            headers["Content-Length"] = "0"
        return headers

    async def checkin_with_init_data(self, init_data: str) -> CheckinResult:
        # 1. 查询用户信息与今日签到状态
        self.logger.info("正在查询 Nebula 账号签到状态...")
        info = await self._fetch_user_info(init_data)
        if info is None:
            return self.error("无法获取 Nebula 用户信息")

        balance = _safe_int(info.get("balance"))
        if info.get("has_check_in", False):
            next_checkin = str(info.get("next_check_in") or "").strip()
            msg = f"今日已签到，下次签到时间: {next_checkin}" if next_checkin else "今日已签到"
            extra = {"下次签到": next_checkin} if next_checkin else None
            self.logger.info("Nebula 今日已签到，当前牛币: %s", balance)
            return self.already_signed(message=msg, total_points=balance, extra_info=extra)

        # 2. 执行签到请求（注意：重复签到时接口业务返回 HTTP 500 JSON，不对此端点做状态码重试）
        self.logger.info("当前牛币余额: %s，正在发起签到...", balance)
        payload = await self._post_checkin(init_data)
        if payload is None:
            return self.error("Nebula 签到请求失败")

        if payload.get("code") == 200:
            data = payload.get("data") or {}
            coin = _safe_int(data.get("coin"))
            refreshed = await self._fetch_user_info(init_data)
            new_balance = _safe_int(refreshed.get("balance")) if refreshed else balance
            self.logger.info("Nebula 签到成功! 获得 %s 牛币，当前余额: %s", coin, new_balance)
            return self.success(
                message="签到成功",
                points_earned=coin,
                total_points=new_balance,
            )

        error_msg = str(payload.get("message", "未知错误"))
        if "Failed to check in" in error_msg:
            # 二次核验状态，避免把真正的服务端错误误判为已签到
            rechecked = await self._fetch_user_info(init_data)
            if rechecked and rechecked.get("has_check_in", False):
                return self.already_signed(
                    message="今日已签到",
                    total_points=_safe_int(rechecked.get("balance")),
                )

        return self.failed(message=error_msg, error=error_msg)

    async def _fetch_user_info(self, init_data: str) -> Optional[dict[str, Any]]:
        try:
            response = await self.http.get(
                f"{self.api_base}{self.info_endpoint}",
                headers=self._build_headers(init_data),
            )
            if response.status_code != 200:
                self.logger.error("获取 Nebula 用户信息失败: HTTP %s", response.status_code)
                return None
            payload = response.json()
            if payload.get("code") == 200:
                data = payload.get("data")
                return data if isinstance(data, dict) else {}
            self.logger.error("获取 Nebula 用户信息业务错误: %s", payload.get("message"))
            return None
        except Exception as exc:
            self.logger.error("获取 Nebula 用户信息异常: %s", exc)
            return None

    async def _post_checkin(self, init_data: str) -> Optional[dict[str, Any]]:
        try:
            response = await self.http.post(
                f"{self.api_base}{self.checkin_endpoint}",
                headers=self._build_headers(init_data, is_post=True),
                retry_on_status=False,
            )
            payload = response.json()
            if isinstance(payload, dict):
                self.logger.debug("Nebula 签到接口响应: %s", payload)
                return payload
            self.logger.error("Nebula 签到响应非 JSON 对象: %s", payload)
            return None
        except Exception as exc:
            self.logger.error("Nebula 签到请求异常: %s", exc)
            return None


def _safe_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
