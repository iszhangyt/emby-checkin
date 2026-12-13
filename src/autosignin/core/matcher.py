"""
文本匹配、积分提取与验证码安全选项匹配工具

集中维护通用正则与选项匹配算法，修复中文/符号按钮清洗后为空字符串导致的误匹配漏洞。
"""
import re
from typing import Optional, Sequence

# 默认获得积分提取正则
DEFAULT_EARNED_PATTERNS: tuple[str, ...] = (
    r"[+＋]\s*(\d+)\s*(?:积分|金币|牛币|花币|分)",
    r"获得了?\s*(\d+)\s*(?:积分|金币|牛币|花币|分)",
    r"签到成功[^\d\n]*(\d+)\s*(?:积分|金币|牛币|花币|分)",
)

# 默认当前总积分提取正则
DEFAULT_TOTAL_PATTERNS: tuple[str, ...] = (
    r"(?:当前|现有|累计|总)?(?:积分|总分)[：:]\s*(\d+)",
    r"(?:积分)?余额[：:]\s*(\d+)",
    r"(?:你|您)的积分[：:]\s*(\d+)",
    r"当前持有[^\d\n]*(\d+)\s*(?:积分|金币|牛币|花币)",
)


def matches_any(text: str, patterns: Sequence[str]) -> bool:
    """检查文本是否命中任一正则表达式"""
    if not text:
        return False
    return any(re.search(pattern, text) for pattern in patterns)


def extract_first_int(text: str, patterns: Sequence[str]) -> Optional[int]:
    """按顺序尝试正则列表，返回首个捕获组中的整数"""
    if not text:
        return None
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            try:
                return int(match.group(1))
            except (IndexError, ValueError):
                continue
    return None


def extract_points(
    text: str,
    earned_patterns: Sequence[str] = DEFAULT_EARNED_PATTERNS,
    total_patterns: Sequence[str] = DEFAULT_TOTAL_PATTERNS,
) -> tuple[Optional[int], Optional[int]]:
    """
    从文本中提取本次获得积分与当前总积分

    Returns:
        (获得积分, 当前总积分) 元组，未匹配到的项为 None
    """
    earned = extract_first_int(text, earned_patterns)
    total = extract_first_int(text, total_patterns)
    return earned, total


def clean_alnum(text: str) -> str:
    """仅保留字母与数字并统一转为大写"""
    return re.sub(r"[^a-zA-Z0-9]", "", text).upper()


def _normalize_general(text: str) -> str:
    """常规标准化：去除空白与常见标点符号，统一小写"""
    return re.sub(r"[\s`\"'‘’“”.,。，!！?？:：;；()（）\[\]【】]+", "", text).lower()


def match_button_option(
    recognized: str,
    options: Sequence[str],
    *,
    alnum_only: bool = False,
) -> Optional[str]:
    """
    将 AI 识别结果安全地匹配到候选按钮列表中

    严格防范空字符串误匹配（例如纯中文按钮经过字母数字清洗后变成 ""，
    旧逻辑中 `"" in result` 恒为 True 会误点无关按钮）。

    匹配优先级：
    1. 去除首尾空白后的忽略大小写精确匹配；
    2. 清洗标准化后的非空精确匹配；
    3. 安全的包含匹配（要求标准化后双方长度均 >= 2，避免空串或单字符误命中，
       多候选命中时选择长度差最小的唯一最优项）。

    Args:
        recognized: AI 返回的原始识别文本
        options: 候选按钮文本列表
        alnum_only: 是否按字母数字验证码模式清洗（如动态字母数字验证码）

    Returns:
        命中的原始按钮文本；无法可靠匹配时返回 None
    """
    if not recognized or not options:
        return None

    raw_target = recognized.strip()
    if not raw_target:
        return None

    # 1. 原文忽略大小写精确匹配
    raw_target_lower = raw_target.lower()
    for option in options:
        if option.strip().lower() == raw_target_lower:
            return option

    normalize = clean_alnum if alnum_only else _normalize_general
    norm_target = normalize(raw_target)
    if not norm_target:
        return None

    # 过滤出清洗后非空的合法候选，彻底消除空字符串误命中
    normalized_candidates: list[tuple[str, str]] = []
    for option in options:
        norm_opt = normalize(option)
        if norm_opt:
            normalized_candidates.append((option, norm_opt))

    if not normalized_candidates:
        return None

    # 2. 标准化精确匹配
    for option, norm_opt in normalized_candidates:
        if norm_opt == norm_target:
            return option

    # 3. 安全包含匹配：双方均至少 2 个有效字符，防止空串/单字误命中
    if len(norm_target) < 2:
        return None

    substring_matches: list[tuple[int, str]] = []
    for option, norm_opt in normalized_candidates:
        if len(norm_opt) < 2:
            continue
        if norm_opt in norm_target or norm_target in norm_opt:
            diff = abs(len(norm_opt) - len(norm_target))
            substring_matches.append((diff, option))

    if not substring_matches:
        return None

    # 选择长度最接近的候选
    substring_matches.sort(key=lambda item: item[0])
    return substring_matches[0][1]


def truncate_text(text: str, max_length: int = 200) -> str:
    """截断过长文本并压缩首尾空白，方便日志与报告展示"""
    cleaned = text.strip()
    if len(cleaned) <= max_length:
        return cleaned
    return f"{cleaned[:max_length]}..."
