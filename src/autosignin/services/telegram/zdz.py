"""
终点站 Emby 签到服务

交互模式：验证码 + 按钮选择型（CaptchaButtonFlow）
机器人：@EmbyPublicBot
流程：
1. 发送 /checkin；
2. 机器人返回带品牌/物品图片的验证消息及候选按钮（或直接返回已签到提示）；
3. AI 识别图片对应类别，点击匹配按钮（答错当日不可重试）；
4. 解析签到成功积分或失败结果。
"""
from ...core.registry import register_service
from ...flows.captcha_button import CaptchaButtonFlow


@register_service("zdz", channel="telegram")
class ZdzHandler(CaptchaButtonFlow):
    """终点站 Emby 签到处理器"""

    points_unit = "积分"
    signin_command = "/checkin"
    signin_button = None
    max_retries = 1
    alnum_captcha = False

    captcha_prompt = (
        "这是一个验证码图片，图片中显示了一个品牌、产品、公司、网站或物品的标识。\n"
        "请识别图片中的内容属于什么类别。\n\n"
        "例如：\n"
        "- 如果图片是 YOUKU/优酷、B站、爱奇艺等，它是“视频网站”\n"
        "- 如果图片是淘宝、京东、拼多多等，它是“购物网站”\n"
        "- 如果图片是路由器、电脑、手机等，它是对应的设备名称\n"
        "- 如果图片是外星人、动物等，它是对应的名称"
    )

    success_patterns = (
        r"签到成功",
        r"获得了?\s*(\d+)\s*积分",
    )
    already_signed_patterns = (
        r"已经签到",
        r"今[日天]已签",
        r"签到机会已用完",
    )
    failed_patterns = (
        r"签到失败",
        r"验证失败",
        r"回答错误",
        r"今日不能再签到",
    )
    earned_patterns = (
        r"获得了?\s*(\d+)\s*积分",
        r"[+＋]\s*(\d+)\s*(?:积分|分)",
    )
    total_patterns = (
        r"总分[：:]\s*(\d+)",
        r"(?:当前|现有|累计|总)?积分[：:]\s*(\d+)",
    )
