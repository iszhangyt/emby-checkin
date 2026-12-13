"""文本正则、积分提取与防空串安全选项匹配单元测试。"""
from autosignin.core.matcher import extract_points, match_button_option


def test_alnum_option_match_prevents_empty_string_false_positive() -> None:
    """
    关键回归用例（还原旧探花日志真实事故）：
    候选按钮仅剩纯中文 '🎊签到' 时，字母数字清洗结果为空字符串 ""，
    必须返回 None，绝不能因为 `"" in "TANHUAS"` 误点签到按钮！
    """
    assert match_button_option("Tanhuas", ["🎊签到"], alnum_only=True) is None
    assert match_button_option("AB12", ["返回主菜单", "🎊签到"], alnum_only=True) is None


def test_alnum_option_match_priority() -> None:
    options = ["ab12", "CD34", "EF56"]
    assert match_button_option("AB12", options, alnum_only=True) == "ab12"
    assert match_button_option("验证码是: cd-34!", options, alnum_only=True) == "CD34"
    assert match_button_option("XXXX", options, alnum_only=True) is None
    assert match_button_option("", options, alnum_only=True) is None


def test_semantic_option_match_for_chinese_categories() -> None:
    options = ["视频网站", "购物网站", "路由器", "动物"]
    assert match_button_option("视频网站", options) == "视频网站"
    assert match_button_option("我认为答案是：购物网站。", options) == "购物网站"
    assert match_button_option("外星飞船", options) is None


def test_extract_points_variants() -> None:
    assert extract_points("签到成功！获得了 12 积分，当前积分: 1869") == (12, 1869)
    assert extract_points("签到成功 | 3 金币\n当前持有 | 2127 金币") == (3, 2127)
    assert extract_points("无积分内容") == (None, None)
