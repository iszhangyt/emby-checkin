"""
Peach Emby 签到服务

交互模式：静态图片验证码 + 文本回复型（CaptchaTextFlow）+ 可选账号状态补查
机器人：@peach_emby_bot
详细流程文档：doc/peach.md

流程（已于 2026-12-14 完成菜单探索、验证码重试、首次签到成功与今日已签到全链路实测）：
1. 发送 `/start` 调出带图主面板（机器人自动删除用户发出的 `/start` 消息；
   若上一次残留验证码等待会话触发 `验证码错误!`，基类自动补发 `/start` 恢复）；
2. 点击 `🕹️签到`（`callback_data="checkin"`）按钮；
3. 状态分支：
   - 今日已签到：原面板不被删除且保留全部按钮，caption 原地编辑为
     `您今天已经签到过了\n💰 当前积分:XXXX\n🪙 当前Peach币:Y`；
   - 未签到：原主面板被自动删除，机器人发送 `500×150` 静态 JPEG 验证码图片，
     caption 为 `请输入验证码(不区分大小写):`；
4. 验证码识别与长度保护：
   - 实测固定为恰好 4 位字母数字（不区分大小写），彩底噪点 + 衬线字体，相邻字符偶发重叠粘连；
   - 识别长度非 4 位时在当前图片上自动纠偏复认一次，避免白白发送必错文本；
5. 发送验证码文本并判定结果：
   - 签到成功：返回带封面图新消息 `🎉 签到成功，获得了 X积分\n💰总积分：XXXX`；
   - 验证码错误：返回 `验证码错误!`，支持重发 `/start` 刷新验证码重试（默认最多 3 次）；
6. 可选后置补查（`options.enrich_info: true`，默认关闭）：
   - 通过 `🔱账号` → `👑账号信息` 提取 15 天保号相关的 `最近观看`/`最近活动` 与非正常 `状态` 告警；
   - 补查超时或异常静默降级，绝不影响主签到结果，且严禁记录用户名/初始密码等敏感字段。
"""
import re
from typing import Any

from ...clients.telegram import find_inline_button, get_message_text
from ...core.registry import register_service
from ...core.result import CheckinResult
from ...flows.captcha_text import CaptchaTextFlow


def _parse_bool_option(value: Any, default: bool = False) -> bool:
    """安全解析服务 options 中的布尔配置项"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1", "yes", "on"):
            return True
        if normalized in ("false", "0", "no", "off"):
            return False
    return default


@register_service("peach", channel="telegram")
class PeachHandler(CaptchaTextFlow):
    """Peach Emby 签到处理器"""

    points_unit = "积分"
    signin_command = "/start"
    signin_button = "签到"
    max_retries = 3
    alnum_only = True
    expected_captcha_length = 4
    max_vision_attempts_per_image = 2

    captcha_prompt = (
        "这是一张包含固定 4 位英文字符（大小写字母与数字）的图形验证码，背景有密集彩色噪点，文字为衬线字体。\n"
        "注意：相邻字符（尤其是前两个字符）可能会部分重叠或粘连，且字符间距可能不均匀，但从左到右严格恰好有 4 个字符。\n"
        "请仔细逐位分辨这 4 个字符（不区分大小写，不要把粘连的两个字母合并成一个），\n"
        "只输出最终的 4 位字母数字结果，不要输出任何空格、标点或解释。"
    )
    captcha_hint_patterns = (
        r"请输入验证码",
        r"验证码",
        r"请输入[^\n]*字符",
    )
    success_patterns = (
        r"签到成功",
        r"获得了?\s*\d+\s*积分",
    )
    already_signed_patterns = (
        r"已经签到",
        r"今[日天]已(?:经)?签到",
        r"已签到过了",
    )
    captcha_error_patterns = (
        r"验证码错误",
        r"验证码已过期",
        r"验证码超时",
    )
    failed_patterns = (
        r"签到失败",
        r"无权签到",
        r"限制签到",
        r"未注册",
        r"尚未注册",
        r"先创建账号",
        r"已封禁",
    )
    earned_patterns = (
        r"获得了?\s*(\d+)\s*积分",
        r"[+＋]\s*(\d+)\s*积分",
    )
    total_patterns = (
        r"总积分\s*[：:]\s*(\d+)",
        r"当前积分\s*[：:]\s*(\d+)",
    )

    peach_coin_pattern = r"(?:当前\s*)?Peach\s*币\s*[：:]\s*(\d+)"

    # 可选补查：👑账号信息 页面关键字与脱敏字段正则（严禁匹配/输出用户名与初始密码）
    account_menu_path = ("账号", "账号信息")
    account_info_keywords = ("个人信息查询", "账户状态", "Emby最近活动时间", "Emby最近观看时间")
    account_status_pattern = r"账户状态\s*[：:]\s*([^\n]+)"
    last_watch_pattern = r"Emby最近观看时间\s*[：:]\s*(\d{4}-\d{2}-\d{2})"
    last_activity_pattern = r"Emby最近活动时间\s*[：:]\s*(\d{4}-\d{2}-\d{2})"

    def extract_extra_info(self, text: str) -> dict[str, str]:
        """提取重复签到回复中附带的 Peach币 余额"""
        extra: dict[str, str] = {}
        match = re.search(self.peach_coin_pattern, text, re.IGNORECASE)
        if match:
            extra["Peach币"] = match.group(1)
        return extra

    def extract_failure_reason(self, text: str) -> str:
        """按失败文本细分明确业务原因"""
        if "封禁" in text:
            return "账号已封禁"
        if "未注册" in text or "尚未注册" in text or "先创建账号" in text:
            return "尚未注册 Emby 账号"
        if "无权" in text or "限制签到" in text:
            return "当前账号无权签到"
        return super().extract_failure_reason(text)

    @classmethod
    def _normalize_account_status(cls, raw_status: str) -> str:
        """去除状态前的状态圆点与空白（如 '🟢 正常' -> '正常'）"""
        cleaned = re.sub(r"^[\s🟢🔴🟡🟠⚪⚫🔵✅❌⚠\ufe0f]+", "", raw_status).strip()
        return cleaned or raw_status.strip()

    async def post_checkin_enrich(self, result: CheckinResult) -> CheckinResult:
        """
        可选后置补查：导航至 🔱账号 -> 👑账号信息，补充 15 天保号活跃日期与非正常状态告警

        因该查询需访问 Emby 后端且单步耗时约 13~15 秒，默认关闭；
        可通过服务配置 `options.enrich_info: true` 按需开启。
        """
        if not _parse_bool_option(self.options.get("enrich_info", False), default=False):
            return result

        info_timeout = min(self.timeout, 25)

        # 若重复签到保留了含“账号”按钮的面板，直接复用以省去一次 /start
        panel_msg = self._last_panel_msg
        if panel_msg is None or find_inline_button(panel_msg, self.account_menu_path[0], partial_match=True) is None:
            panel_msg = await self._open_panel_message(timeout=info_timeout)
            if panel_msg is None:
                self.logger.warning("补查 Peach 账号信息时唤起主面板超时，保留原签到结果")
                return result

        self.logger.debug("正在导航至 🔱账号 -> 👑账号信息 补查保号活跃状态...")
        info_msg = await self.session.navigate_menu(
            panel_msg,
            self.account_menu_path,
            timeout=info_timeout,
        )
        if info_msg is None:
            self.logger.warning("补查 Peach 账号信息超时或菜单导航失败，保留原签到结果")
            return result

        info_text = get_message_text(info_msg)
        if not info_text or not any(kw in info_text for kw in self.account_info_keywords):
            self.logger.debug("补查返回内容未包含预期账号信息特征，忽略")
            return result

        enriched_fields: list[str] = []

        watch_match = re.search(self.last_watch_pattern, info_text)
        if watch_match:
            watch_date = watch_match.group(1).strip()
            result.extra_info["最近观看"] = watch_date
            enriched_fields.append(f"最近观看={watch_date}")
        else:
            activity_match = re.search(self.last_activity_pattern, info_text)
            if activity_match:
                activity_date = activity_match.group(1).strip()
                result.extra_info["最近活动"] = activity_date
                enriched_fields.append(f"最近活动={activity_date}")

        status_match = re.search(self.account_status_pattern, info_text)
        if status_match:
            account_status = self._normalize_account_status(status_match.group(1))
            if account_status and account_status != "正常":
                result.extra_info["状态"] = account_status
                enriched_fields.append(f"状态={account_status}")

        if enriched_fields:
            self.logger.info("已通过账号信息页补全状态: %s", ", ".join(enriched_fields))

        return result
