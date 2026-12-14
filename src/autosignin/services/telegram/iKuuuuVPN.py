"""
iKuuuuVPN 签到服务

交互模式：直接命令签到型（BaseTelegramHandler）+ `/traffic` 后置流量补查
机器人：@iKuuuu_VPN_bot
详细流程文档：doc/iKuuuuVPN.md

流程（已于 2026-12-14 完成首次签到、重复签到与流量补查全链路实测）：
1. 直接发送 `/checkin`（`/start` 无响应，无菜单按钮、无验证码）；
2. 状态判定：
   - 今日已签到：`您今天已经签过到了！` -> `ALREADY_SIGNED`；
   - 首次签到成功：`签到成功！获得了 953 MB 流量！` -> `SUCCESS` 并提取本次获得流量（MB）；
   - 业务明确失败（未绑定/封禁/停用/无权/未开启签到，待实测确认）-> `FAILED`；
   - 其他未识别文本 -> 严格返回 `UNKNOWN`，绝不兜底假成功；
3. 后置补查（`post_checkin_enrich`）：
   - 主签到成功或今日已签到时，默认自动发送 `/traffic` 查询当前剩余流量与今日用量，
     写入 `extra_info["剩余流量"]` 与 `extra_info["今日已用"]`；
   - 可通过 `options.enrich_info: false` 关闭；补查超时或异常时静默降级，绝不影响主签到结果。
"""
import re
from typing import Any, Optional

from ...clients.telegram import get_message_text
from ...core.matcher import matches_any, truncate_text
from ...core.registry import register_service
from ...core.result import CheckinResult
from ...core.utils import parse_bool
from ...flows.base import BaseTelegramHandler

# 流量单位到 MB 的换算系数
_UNIT_TO_MB: dict[str, float] = {
    "B": 1.0 / (1024.0 * 1024.0),
    "KB": 1.0 / 1024.0,
    "MB": 1.0,
    "GB": 1024.0,
    "TB": 1024.0 * 1024.0,
}

# 签到获得流量提取正则（多字符单位优先并约束非字母后界，可选“流量”后缀）
_EARNED_TRAFFIC_RE = re.compile(
    r"获得了?\s*(\d+(?:\.\d+)?)\s*(TB|GB|MB|KB|B)(?![A-Za-z])(?:\s*流量)?",
    re.IGNORECASE,
)

# /traffic 剩余流量与今日已使用提取正则（支持超额负值与多字符单位优先）
_REMAINING_TRAFFIC_RE = re.compile(
    r"未使用\s*(-?\d+(?:\.\d+)?\s*(?:PB|TB|GB|MB|KB|B))(?![A-Za-z])(?:\s*\(?(\d+(?:\.\d+)?%)\)?)?",
    re.IGNORECASE,
)
_TODAY_USED_RE = re.compile(
    r"今日已使用\s*(-?\d+(?:\.\d+)?\s*(?:PB|TB|GB|MB|KB|B))(?![A-Za-z])",
    re.IGNORECASE,
)


def parse_earned_mb(text: str) -> Optional[int | float]:
    """从签到成功文本中提取本次获得的流量并统一换算为 MB"""
    if not text:
        return None
    match = _EARNED_TRAFFIC_RE.search(text)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2).upper()
    mb_value = value * _UNIT_TO_MB.get(unit, 1.0)
    if mb_value.is_integer():
        return int(mb_value)
    rounded = round(mb_value, 2)
    if rounded == 0 and mb_value > 0:
        return round(mb_value, 4)
    return rounded


def _compact_size(raw: str) -> str:
    """压缩流量字符串内部多余空格并统一单位大写"""
    return re.sub(r"\s+", "", raw).upper()


@register_service("iKuuuuVPN", channel="telegram")
class IkuuuuVpnHandler(BaseTelegramHandler):
    """iKuuuuVPN 签到处理器"""

    points_unit = "MB"
    checkin_command = "/checkin"
    traffic_command = "/traffic"

    already_signed_patterns: tuple[str, ...] = (
        r"已经签过?到了?",
        r"今[天日]已签过?到了?",
    )
    success_patterns: tuple[str, ...] = (
        r"(?<!未)(?<!未能)(?<!没有)签到成功",
    )
    # SSPanel-Uim 常见未绑定/无权/异常失败文案（待实测补充确认）
    failed_patterns: tuple[str, ...] = (
        r"未绑定",
        r"先绑定",
        r"绑定账号",
        r"找不到.{0,8}用户",
        r"账号不存在",
        r"无权",
        r"封禁",
        r"停用",
        r"签到失败",
        r"无法签到",
        r"未开启签到",
        r"暂未开启",
    )

    traffic_keywords: tuple[str, ...] = ("流量状况", "未使用")

    def _extract_failure_reason(self, text: str) -> str:
        """从失败回复中提炼简洁的失败原因（优先匹配具体状态，避免被“绑定”等泛词遮蔽）"""
        if "封禁" in text:
            return "账号已封禁"
        if "停用" in text:
            return "账号已停用"
        if "无权" in text:
            return "无权签到"
        if "未开启" in text or "暂未开启" in text:
            return "站点暂未开启签到"
        if any(kw in text for kw in ("未绑定", "先绑定", "绑定账号")):
            return "未绑定账号"
        return truncate_text(text, 80)

    def _parse_checkin_reply(self, text: str) -> CheckinResult:
        """按优先级解析 /checkin 回复文本（已签到 -> 失败 -> 成功 -> 未知）"""
        if matches_any(text, self.already_signed_patterns):
            self.logger.info("[%s] 今日已签到", self.service_name)
            return self.already_signed(message=text)

        if matches_any(text, self.failed_patterns):
            reason = self._extract_failure_reason(text)
            self.logger.warning("[%s] 签到失败: %s", self.service_name, reason)
            return self.failed(message=text, error=reason)

        if matches_any(text, self.success_patterns):
            earned = parse_earned_mb(text)
            self.logger.info("[%s] 签到成功，获得: %s %s", self.service_name, earned, self.points_unit)
            return self.success(message=text, points_earned=earned)

        self.logger.warning("[%s] 收到无法识别的响应: %s", self.service_name, truncate_text(text, 120))
        return self.unknown(text, reason="无法识别 iKuuuuVPN 签到响应")

    async def checkin(self) -> CheckinResult:
        self.logger.info("[%s] 开始执行签到...", self.service_name)
        reply = await self.session.send_and_wait_reply(
            self.checkin_command,
            timeout=self.timeout,
        )
        if reply is None:
            return self.timeout_result(f"发送 {self.checkin_command} 后等待回复超时 ({self.timeout}s)")

        reply_text = get_message_text(reply)
        if not reply_text:
            return self.unknown("", reason="收到空的签到回复消息")

        return self._parse_checkin_reply(reply_text)

    @classmethod
    def _is_traffic_reply(cls, message: Any) -> bool:
        """判断消息是否为 /traffic 流量状况回复"""
        text = get_message_text(message)
        return any(keyword in text for keyword in cls.traffic_keywords)

    async def post_checkin_enrich(self, result: CheckinResult) -> CheckinResult:
        """
        签到成功或今日已签到后，发送 /traffic 补查当前剩余流量与今日用量

        可通过服务配置 `options.enrich_info: false` 关闭。
        """
        if not parse_bool(self.options.get("enrich_info", True), default=True):
            return result

        info_timeout = min(self.timeout, 10)
        self.logger.debug("正在发送 %s 补查当前流量状况...", self.traffic_command)
        traffic_msg = await self.session.send_and_wait_reply(
            self.traffic_command,
            timeout=info_timeout,
            predicate=self._is_traffic_reply,
        )
        if traffic_msg is None:
            self.logger.warning("补查 %s 超时，保留原签到结果", self.traffic_command)
            return result

        traffic_text = get_message_text(traffic_msg)
        if not traffic_text:
            return result

        enriched_fields: list[str] = []

        # 1. 提取剩余流量与剩余百分比
        remaining_match = _REMAINING_TRAFFIC_RE.search(traffic_text)
        if remaining_match:
            size_str = _compact_size(remaining_match.group(1))
            percent_str = remaining_match.group(2)
            remaining_display = f"{size_str} ({percent_str})" if percent_str else size_str
            result.extra_info["剩余流量"] = remaining_display
            enriched_fields.append(f"剩余流量={remaining_display}")

        # 2. 提取今日已使用流量
        today_match = _TODAY_USED_RE.search(traffic_text)
        if today_match:
            today_display = _compact_size(today_match.group(1))
            result.extra_info["今日已用"] = today_display
            enriched_fields.append(f"今日已用={today_display}")

        if enriched_fields:
            self.logger.info("已通过 %s 补全信息: %s", self.traffic_command, ", ".join(enriched_fields))

        return result
