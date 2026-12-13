"""
Telegram Bot 通知推送实现

特性：
- 使用 HTML 模式并对所有动态字段执行 html.escape()，彻底避免特殊字符触发 400 错误；
- 自动按 4096 字符上限分片发送，防止多账号/长报告被截断或拒收；
- 集成统一超时与指数退避重试。
"""
import html
import logging
from typing import Optional

from ..core.config import NotificationChannelConfig
from ..core.http_client import RetryAsyncClient
from ..core.matcher import truncate_text
from ..core.registry import register_notifier
from ..core.result import CheckinReport, CheckinResult, CheckinStatus
from .base import BaseNotifier

logger = logging.getLogger(__name__)

TELEGRAM_MAX_MESSAGE_LENGTH = 4096


def render_telegram_html(report: CheckinReport) -> str:
    """
    将签到报告渲染为统一、紧凑、美观的 Telegram HTML 格式

    设计原则：
    - 按账号/通道分组展示，避免多服务重复账号名；
    - 仅展示结构化指标（状态、积分变动、当前余额、自定义 extra_info、简明错误原因），
      不将杂乱的机器人原始文本拼入推送消息（原始响应保留在日志和控制台便于排查）。
    """
    finished_at = (report.end_time or report.start_time).strftime("%Y-%m-%d %H:%M")
    header_lines = [
        f"<b>📊 自动签到报告</b> · <code>{finished_at}</code>",
        (
            f"总计 <b>{report.total_count}</b> · "
            f"✅ {report.success_count} · "
            f"📝 {report.already_count} · "
            f"❌ {report.failed_count}"
        ),
    ]

    blocks: list[str] = ["\n".join(header_lines)]

    if report.results:
        # 按 (channel, account_name) 保序分组
        groups: dict[tuple[str, str], list[CheckinResult]] = {}
        for item in report.results:
            key = (item.channel, item.account_name)
            groups.setdefault(key, []).append(item)

        for (channel, account_name), items in groups.items():
            blocks.append(_render_group_html(channel, account_name, items))

    if report.duration_seconds is not None:
        blocks.append(f"⏱️ 耗时 <code>{report.duration_seconds:.1f}s</code>")

    return "\n\n".join(blocks)


def _render_group_html(
    channel: str,
    account_name: str,
    items: list[CheckinResult],
) -> str:
    """渲染单个账号或独立任务分组"""
    group_icon = "🌐" if channel == "http" else "👤"
    lines = [f"{group_icon} <b>{html.escape(account_name)}</b>"]

    total = len(items)
    for idx, result in enumerate(items):
        is_last = idx == total - 1
        branch = "└" if is_last else "├"
        indent = "    " if is_last else "│   "

        service = html.escape(result.service_name)
        label = html.escape(result.status_label)
        lines.append(f"{branch} {result.emoji} <b>{service}</b> · {label}")

        detail_line = _build_result_detail_html(result)
        if detail_line:
            lines.append(f"{indent}└ {detail_line}")

    return "\n".join(lines)


def _build_result_detail_html(result: CheckinResult) -> str:
    """提炼结构化精炼详情（不拼入机器人原始长文本）"""
    parts: list[str] = []
    unit = html.escape(result.points_unit)

    if result.status == CheckinStatus.SUCCESS:
        if result.points_earned is not None:
            parts.append(f"<code>+{result.points_earned}</code> {unit}")
        if result.total_points is not None:
            parts.append(f"当前 <code>{result.total_points}</code> {unit}")
    elif result.status == CheckinStatus.ALREADY_SIGNED:
        if result.total_points is not None:
            parts.append(f"当前 <code>{result.total_points}</code> {unit}")
    else:
        if result.error:
            first_line = result.error.strip().splitlines()[0]
            parts.append(f"原因: <code>{html.escape(truncate_text(first_line, 100))}</code>")

    for key, value in result.extra_info.items():
        if value:
            parts.append(f"{html.escape(key)}: <code>{html.escape(truncate_text(str(value), 60))}</code>")

    return " ｜ ".join(parts)


def split_message_chunks(text: str, max_length: int = TELEGRAM_MAX_MESSAGE_LENGTH) -> list[str]:
    """
    将长消息切分为不超过 max_length 的片段

    优先按空行段落（单条服务摘要）边界切分，尽量不拆散同一条服务的标题与详情；
    若单个段落超长则降级按行切分，若单行仍超长则硬切分兜底。
    """
    if len(text) <= max_length:
        return [text]

    def _split_oversized_block(block: str) -> list[str]:
        parts: list[str] = []
        buf = ""
        for line in block.splitlines(keepends=True):
            if len(line) > max_length:
                if buf:
                    parts.append(buf.rstrip("\n"))
                    buf = ""
                for start in range(0, len(line), max_length):
                    seg = line[start : start + max_length].rstrip("\n")
                    if seg:
                        parts.append(seg)
                continue
            if len(buf) + len(line) > max_length:
                parts.append(buf.rstrip("\n"))
                buf = line
            else:
                buf += line
        if buf.strip():
            parts.append(buf.rstrip("\n"))
        return parts

    chunks: list[str] = []
    current = ""
    for block in text.split("\n\n"):
        if len(block) > max_length:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split_oversized_block(block))
            continue

        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) > max_length:
            chunks.append(current)
            current = block
        else:
            current = candidate

    if current.strip():
        chunks.append(current)

    return chunks


@register_notifier("telegram")
class TelegramBotNotifier(BaseNotifier):
    """通过 Telegram Bot API 推送签到报告"""

    API_BASE = "https://api.telegram.org"

    def __init__(
        self,
        config: NotificationChannelConfig,
        *,
        timeout: int = 30,
        max_retries: int = 2,
        http_client: Optional[RetryAsyncClient] = None,
    ):
        super().__init__(config, timeout=timeout, max_retries=max_retries)
        self.bot_token = str(config.get_option("bot_token", "") or "").strip()
        self.target = str(config.get_option("target", "") or "").strip()
        self._http_client = http_client

    async def send(self, report: CheckinReport) -> bool:
        if not self.bot_token:
            logger.warning("Telegram 推送渠道未配置 bot_token，跳过推送")
            return False
        if not self.target:
            logger.warning("Telegram 推送渠道未配置 target，跳过推送")
            return False

        html_text = render_telegram_html(report)
        chunks = split_message_chunks(html_text, TELEGRAM_MAX_MESSAGE_LENGTH)
        url = f"{self.API_BASE}/bot{self.bot_token}/sendMessage"

        http = self._http_client or RetryAsyncClient(
            timeout=self.timeout,
            max_retries=self.max_retries,
        )

        logger.info("正在通过 Telegram Bot 推送签到报告到 %s（共 %d 片）", self.target, len(chunks))
        all_ok = True
        for index, chunk in enumerate(chunks, start=1):
            try:
                response = await http.post(
                    url,
                    json={
                        "chat_id": self.target,
                        "text": chunk,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    },
                )
                if response.status_code == 200:
                    payload = response.json()
                    if payload.get("ok"):
                        continue
                    logger.error(
                        "Telegram 推送第 %d/%d 片失败: %s",
                        index,
                        len(chunks),
                        payload.get("description", "未知错误"),
                    )
                    all_ok = False
                else:
                    logger.error(
                        "Telegram 推送第 %d/%d 片失败: HTTP %s - %s",
                        index,
                        len(chunks),
                        response.status_code,
                        response.text[:200],
                    )
                    all_ok = False
            except Exception as exc:
                logger.error("Telegram 推送第 %d/%d 片异常: %s", index, len(chunks), exc)
                all_ok = False

        if all_ok:
            logger.info("Telegram 签到报告推送成功")
        return all_ok
