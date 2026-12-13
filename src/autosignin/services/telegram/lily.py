"""
Lily Emby 签到服务

交互模式：直接按钮签到型（DirectButtonFlow）
机器人：@lilyembybot
流程：
1. 发送 /start 调出面板；
2. 点击“签到”按钮；
3. 若无权签到或已签到，通过回调弹窗返回提示；
4. 若签到成功，原面板被删除，机器人发送包含获得金币与当前持有金币的新消息。
"""
from ...core.registry import register_service
from ...flows.direct_button import DirectButtonFlow


@register_service("lily", channel="telegram")
class LilyHandler(DirectButtonFlow):
    """Lily Emby 签到处理器"""

    points_unit = "金币"
    signin_command = "/start"
    signin_button = "签到"
    wait_callback = True

    success_patterns = (
        r"签到成功",
        r"当前持有.*金币",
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

    def extract_failure_reason(self, text: str) -> str:
        if "无权" in text:
            return "无权签到"
        return super().extract_failure_reason(text)
