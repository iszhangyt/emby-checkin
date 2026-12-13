"""
Peach Emby 签到服务

交互模式：验证码 + 文本回复型（CaptchaTextFlow）
机器人：@peach_emby_bot
流程：
1. 发送 /start 调出面板；
2. 点击“签到”按钮；
3. 若已签到，原面板会被直接编辑为“您今天已经签到过了”；
4. 若未签到，机器人发送带静态图片验证码的新消息，AI 识别字母数字后直接发送文本；
5. 验证码错误时可重新发送 /start 重试（默认最多 3 次）。
"""
from ...core.registry import register_service
from ...flows.captcha_text import CaptchaTextFlow


@register_service("peach", channel="telegram")
class PeachHandler(CaptchaTextFlow):
    """Peach Emby 签到处理器"""

    points_unit = "积分"
    signin_command = "/start"
    signin_button = "签到"
    max_retries = 3
    alnum_only = True

    captcha_prompt = (
        "这是一个验证码图片，请识别图片中的字符（字母和数字）。\n"
        "验证码通常是 4-6 个字符，由字母和数字组成。\n"
        "请直接返回识别到的验证码文字，不要有任何解释或多余内容。"
    )
    captcha_hint_patterns = (
        r"请输入验证码",
        r"验证码",
    )
    success_patterns = (
        r"签到成功",
        r"获得了.*积分",
    )
    already_signed_patterns = (
        r"已经签到",
        r"今天已签到",
        r"已签到过了",
        r"今天已经签到过了",
        r"您今天已经签到过了",
    )
    captcha_error_patterns = (
        r"验证码错误",
    )
    failed_patterns = (
        r"签到失败",
    )
    earned_patterns = (
        r"获得了?\s*(\d+)\s*积分",
        r"[+＋]\s*(\d+)\s*积分",
    )
    total_patterns = (
        r"总积分[：:]\s*(\d+)",
        r"当前积分[：:]?\s*(\d+)",
    )
