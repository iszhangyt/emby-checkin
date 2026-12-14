"""
签到结果与报告数据结构

采用通用命名（不再绑定 Emby），严格区分成功、已签到、失败、错误、超时、
未找到处理器与无法识别（UNKNOWN），杜绝将未知响应误报为成功。
"""
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class CheckinStatus(Enum):
    """通用签到结果状态枚举"""

    SUCCESS = "success"            # 签到成功
    ALREADY_SIGNED = "already"     # 今日已签到
    FAILED = "failed"              # 业务明确返回失败（如无权签到、验证错误耗尽重试）
    ERROR = "error"                # 运行时或配置异常
    TIMEOUT = "timeout"            # 等待响应或请求超时
    NO_HANDLER = "no_handler"      # 未找到对应名称的处理器
    UNKNOWN = "unknown"            # 收到响应但无法匹配任何已知状态（禁止兜底报成功）


STATUS_EMOJI: dict[CheckinStatus, str] = {
    CheckinStatus.SUCCESS: "✅",
    CheckinStatus.ALREADY_SIGNED: "📝",
    CheckinStatus.FAILED: "❌",
    CheckinStatus.ERROR: "⚠️",
    CheckinStatus.TIMEOUT: "⏰",
    CheckinStatus.NO_HANDLER: "🚫",
    CheckinStatus.UNKNOWN: "❓",
}

STATUS_LABEL: dict[CheckinStatus, str] = {
    CheckinStatus.SUCCESS: "签到成功",
    CheckinStatus.ALREADY_SIGNED: "今日已签到",
    CheckinStatus.FAILED: "签到失败",
    CheckinStatus.ERROR: "执行异常",
    CheckinStatus.TIMEOUT: "执行超时",
    CheckinStatus.NO_HANDLER: "缺少处理器",
    CheckinStatus.UNKNOWN: "状态未知",
}

# 归类为未成功的全部异常/失败状态
FAILURE_STATUSES = frozenset({
    CheckinStatus.FAILED,
    CheckinStatus.ERROR,
    CheckinStatus.TIMEOUT,
    CheckinStatus.NO_HANDLER,
    CheckinStatus.UNKNOWN,
})


@dataclass
class CheckinResult:
    """单次服务签到结果"""

    status: CheckinStatus
    service_name: str
    account_name: str
    channel: str = "telegram"
    message: str = ""
    points_earned: Optional[int | float] = None
    total_points: Optional[int | float] = None
    points_unit: str = "积分"
    extra_info: dict[str, str] = field(default_factory=dict)
    error: Optional[str] = None
    timestamp: datetime = field(default_factory=datetime.now)

    @property
    def is_success(self) -> bool:
        """是否达成签到目标（新签到成功或今日已签到）"""
        return self.status in (CheckinStatus.SUCCESS, CheckinStatus.ALREADY_SIGNED)

    @property
    def emoji(self) -> str:
        return STATUS_EMOJI.get(self.status, "❓")

    @property
    def status_label(self) -> str:
        return STATUS_LABEL.get(self.status, self.status.value)

    def to_plain_summary(self) -> str:
        """生成供控制台展示的纯文本单条摘要"""
        lines = [f"{self.emoji} {self.service_name} ({self.account_name}) [{self.status_label}]"]

        if self.status == CheckinStatus.SUCCESS:
            if self.points_earned is not None:
                lines.append(f"   获得{self.points_unit}: +{self.points_earned}")
            if self.total_points is not None:
                lines.append(f"   当前{self.points_unit}: {self.total_points}")
            for key, value in self.extra_info.items():
                if value:
                    lines.append(f"   {key}: {value}")
            if self.message:
                lines.append(f"   原始响应: {self.message}")
        elif self.status == CheckinStatus.ALREADY_SIGNED:
            if self.total_points is not None:
                lines.append(f"   当前{self.points_unit}: {self.total_points}")
            for key, value in self.extra_info.items():
                if value:
                    lines.append(f"   {key}: {value}")
            if self.message:
                lines.append(f"   原始响应: {self.message}")
        else:
            if self.error:
                lines.append(f"   原因: {self.error}")
            for key, value in self.extra_info.items():
                if value:
                    lines.append(f"   {key}: {value}")
            if self.message:
                lines.append(f"   原始响应: {self.message}")

        return "\n".join(lines)


@dataclass
class CheckinReport:
    """全量签到汇总报告"""

    results: list[CheckinResult] = field(default_factory=list)
    start_time: datetime = field(default_factory=datetime.now)
    end_time: Optional[datetime] = None

    def add_result(self, result: CheckinResult) -> None:
        """追加单次签到结果"""
        self.results.append(result)

    def finalize(self) -> None:
        """标记本次执行结束并记录结束时间"""
        self.end_time = datetime.now()

    @property
    def total_count(self) -> int:
        return len(self.results)

    @property
    def success_count(self) -> int:
        return sum(1 for item in self.results if item.status == CheckinStatus.SUCCESS)

    @property
    def already_count(self) -> int:
        return sum(1 for item in self.results if item.status == CheckinStatus.ALREADY_SIGNED)

    @property
    def failed_count(self) -> int:
        """统计所有未成功条目（涵盖 FAILED/ERROR/TIMEOUT/NO_HANDLER/UNKNOWN）"""
        return sum(1 for item in self.results if item.status in FAILURE_STATUSES)

    @property
    def duration_seconds(self) -> Optional[float]:
        if self.end_time is None:
            return None
        return max(0.0, (self.end_time - self.start_time).total_seconds())

    def to_plain_text(self) -> str:
        """生成终端打印用的纯文本报告"""
        lines = [
            "📊 自动签到报告",
            f"总计: {self.total_count} | ✅ {self.success_count} | 📝 {self.already_count} | ❌ {self.failed_count}",
            "",
        ]

        if self.results:
            lines.append("-" * 40)
            for item in self.results:
                lines.append(item.to_plain_summary())
                lines.append("")

        if self.duration_seconds is not None:
            lines.append(f"⏱️ 耗时: {self.duration_seconds:.1f}s")

        return "\n".join(lines).rstrip()
