"""
签到结果数据结构

定义签到操作的结果状态和数据。
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
from datetime import datetime


class SigninStatus(Enum):
    """签到状态枚举"""
    SUCCESS = "success"           # 签到成功
    ALREADY_SIGNED = "already"    # 今日已签到
    FAILED = "failed"             # 签到失败
    ERROR = "error"               # 发生错误
    TIMEOUT = "timeout"           # 超时
    NO_HANDLER = "no_handler"     # 无对应处理器


@dataclass
class SigninResult:
    """
    单次签到结果
    
    Attributes:
        status: 签到状态
        emby_name: Emby 服名称
        account_name: Telegram 账号名称
        message: 签到结果消息（机器人返回的消息）
        points_earned: 本次获得的积分（如果有）
        total_points: 当前总积分（如果显示）
        error: 错误信息（如果有）
        timestamp: 签到时间
    """
    status: SigninStatus
    emby_name: str
    account_name: str
    message: str = ""
    points_earned: Optional[int] = None
    total_points: Optional[int] = None
    error: Optional[str] = None
    timestamp: datetime = field(default_factory=datetime.now)
    
    @property
    def is_success(self) -> bool:
        """是否签到成功（包括已签到）"""
        return self.status in (SigninStatus.SUCCESS, SigninStatus.ALREADY_SIGNED)
    
    def to_summary(self) -> str:
        """生成摘要文本"""
        status_emoji = {
            SigninStatus.SUCCESS: "✅",
            SigninStatus.ALREADY_SIGNED: "📝",
            SigninStatus.FAILED: "❌",
            SigninStatus.ERROR: "⚠️",
            SigninStatus.TIMEOUT: "⏰",
            SigninStatus.NO_HANDLER: "🚫",
        }
        emoji = status_emoji.get(self.status, "❓")
        
        lines = [f"{emoji} **{self.emby_name}** ({self.account_name})"]
        
        if self.status == SigninStatus.SUCCESS:
            if self.points_earned is not None:
                lines.append(f"   获得积分: +{self.points_earned}")
            if self.total_points is not None:
                lines.append(f"   当前积分: {self.total_points}")
            if self.message:
                lines.append(f"   {self.message}")
        elif self.status == SigninStatus.ALREADY_SIGNED:
            lines.append("   今日已签到")
            if self.total_points is not None:
                lines.append(f"   当前积分: {self.total_points}")
        elif self.error:
            lines.append(f"   错误: {self.error}")
        elif self.message:
            lines.append(f"   {self.message}")
            
        return "\n".join(lines)


@dataclass
class SigninReport:
    """
    签到报告汇总
    
    汇总所有签到结果，用于推送通知。
    """
    results: list[SigninResult] = field(default_factory=list)
    start_time: datetime = field(default_factory=datetime.now)
    end_time: Optional[datetime] = None
    
    def add_result(self, result: SigninResult) -> None:
        """添加一个签到结果"""
        self.results.append(result)
    
    def finalize(self) -> None:
        """完成报告，记录结束时间"""
        self.end_time = datetime.now()
    
    @property
    def success_count(self) -> int:
        """成功数量"""
        return sum(1 for r in self.results if r.status == SigninStatus.SUCCESS)
    
    @property
    def already_count(self) -> int:
        """已签到数量"""
        return sum(1 for r in self.results if r.status == SigninStatus.ALREADY_SIGNED)
    
    @property
    def failed_count(self) -> int:
        """失败数量"""
        return sum(1 for r in self.results if r.status in (
            SigninStatus.FAILED, SigninStatus.ERROR, SigninStatus.TIMEOUT
        ))
    
    def to_message(self) -> str:
        """生成推送消息"""
        lines = ["📊 **Emby 签到报告**", ""]
        
        # 统计摘要
        total = len(self.results)
        lines.append(f"总计: {total} | ✅ {self.success_count} | 📝 {self.already_count} | ❌ {self.failed_count}")
        lines.append("")
        
        # 各账号结果
        if self.results:
            lines.append("---")
            for result in self.results:
                lines.append(result.to_summary())
                lines.append("")
        
        # 时间信息
        if self.end_time:
            duration = (self.end_time - self.start_time).total_seconds()
            lines.append(f"⏱️ 耗时: {duration:.1f}s")
        
        return "\n".join(lines)
