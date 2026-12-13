"""
Lily Emby 签到服务

交互模式：直接按钮签到型（DirectButtonFlow）+ `/myinfo` 后置信息补查
机器人：@lilyembybot
详细流程文档：doc/lily.md

流程（已于 2026-12-13 / 2026-12-14 完成重复签到与首次签到全链路实测）：
1. 发送 `/start` 调出带图主面板（机器人会自动清理用户发出的 `/start` 消息）；
2. 点击 `🎯 签到`（`callback_data="checkin"`）按钮；
3. 状态判定：
   - 今日已签到：原面板保留，通过回调弹窗返回 `⭕ 您今天已经签到过了！...`（不含金币数）；
   - 无权签到：通过回调弹窗返回无权提示；
   - 首次签到成功：原主面板被删除，机器人发送持久保留的金币结果新消息，并附带通用回调弹窗 `✔️ Done!`；
4. 后置补查（`post_checkin_enrich`）：
   - 当签到成功或今日已签到时，自动发送 `/myinfo`（带消息特征过滤防系统推送干扰），
     补全 `total_points`（尤其适用于重复签到）并提取 `到期` 时间与非正常状态告警至 `extra_info`；
   - 补查超时或异常时静默降级，绝不影响主签到结果。
"""
import re
from typing import Any

from ...clients.telegram import get_message_text
from ...core.matcher import extract_first_int
from ...core.registry import register_service
from ...core.result import CheckinResult
from ...flows.direct_button import DirectButtonFlow


def _parse_bool_option(value: Any, default: bool = True) -> bool:
    """安全解析服务 options 中的布尔配置项"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("false", "0", "no", "off"):
            return False
        if normalized in ("true", "1", "yes", "on"):
            return True
    return default


@register_service("lily", channel="telegram")
class LilyHandler(DirectButtonFlow):
    """Lily Emby 签到处理器"""

    points_unit = "金币"
    signin_command = "/start"
    signin_button = "签到"
    wait_callback = True
    info_command = "/myinfo"

    success_patterns = (
        r"签到成功",
        r"当前持有[^\n]*金币",
    )
    already_signed_patterns = (
        r"已经签到",
        r"今天已经签到过了",
    )
    failed_patterns = (
        r"无权签到",
        r"您无权",
        r"签到失败",
    )
    earned_patterns = (
        r"签到成功[^\d\n]*(\d+)\s*金币",
        r"获得[^\d\n]*(\d+)\s*金币",
    )
    total_patterns = (
        r"当前持有[^\d\n]*(\d+)\s*金币",
    )

    # /myinfo 状态页独有识别关键字（避开“到期时间”，防止命中“账号即将到期，到期时间为：...”系统推送）
    info_keywords = ("持有金币", "积分金币", "当前状态", "识别のID")
    info_balance_patterns = (
        r"持有金币[^\d\n]*(\d+)",
        r"积分金币[^\d\n]*(\d+)",
    )
    info_expire_pattern = r"到期时间\s*[|｜：:]\s*(\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?)"
    info_status_pattern = r"当前状态\s*[|｜：:]\s*([^\n]+)"

    def extract_failure_reason(self, text: str) -> str:
        if "无权" in text:
            return "无权签到"
        return super().extract_failure_reason(text)

    @classmethod
    def _is_myinfo_reply(cls, message: Any) -> bool:
        text = get_message_text(message)
        return any(keyword in text for keyword in cls.info_keywords)

    async def post_checkin_enrich(self, result: CheckinResult) -> CheckinResult:
        """
        发送 /myinfo 补全当前金币余额（解决重复签到弹窗无余额问题）与到期/状态信息

        可通过服务配置 `options.enrich_info: false` 按需关闭。
        """
        if not _parse_bool_option(self.options.get("enrich_info", True), default=True):
            return result

        info_timeout = min(self.timeout, 10)
        self.logger.debug("正在发送 %s 补查账号余额与到期信息...", self.info_command)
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

        enriched_fields: list[str] = []

        # 1. 补全当前持有金币（优先保留主签到已提取的数值，缺失时由 /myinfo 补齐）
        if result.total_points is None:
            balance = extract_first_int(info_text, self.info_balance_patterns)
            if balance is not None:
                result.total_points = balance
                enriched_fields.append(f"当前金币={balance}")

        # 2. 提取到期时间写入 extra_info，便于每日推送一眼掌握续期时间
        expire_match = re.search(self.info_expire_pattern, info_text)
        if expire_match:
            expire_str = expire_match.group(1).strip()
            result.extra_info["到期"] = expire_str
            enriched_fields.append(f"到期={expire_str}")

        # 3. 仅当账号状态非“正常”时在推送中额外告警
        status_match = re.search(self.info_status_pattern, info_text)
        if status_match:
            account_status = status_match.group(1).strip()
            if account_status and account_status != "正常":
                result.extra_info["状态"] = account_status
                enriched_fields.append(f"状态={account_status}")

        if enriched_fields:
            self.logger.info("已通过 %s 补全信息: %s", self.info_command, ", ".join(enriched_fields))

        return result
