"""
跨模块通用纯函数工具集

仅收敛多个服务与流程模块共同依赖的无状态基础纯函数：
- parse_bool: 统一解析 YAML/JSON 中的布尔配置（兼容布尔值与常见真假字符串）
- safe_int: 安全整数转换（显式排除 bool 被误转为 0/1）
- is_valid_http_url: 校验标准 HTTP/HTTPS URL 合法性
- extract_origin: 从 URL 中提取 `scheme://netloc` 源站地址
"""
from typing import Any, Optional
from urllib.parse import urlparse


def parse_bool(value: Any, *, default: bool = False) -> bool:
    """安全解析布尔配置项（兼容原生 bool 与 true/false/1/0/yes/no/on/off 字符串）"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    return default


def safe_int(value: Any) -> Optional[int]:
    """安全将值转换为整数；对 None、bool 及非法值返回 None"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def is_valid_http_url(url: str) -> bool:
    """校验字符串是否为包含协议与主机名的合法 HTTP/HTTPS URL"""
    if not url or not isinstance(url, str):
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def extract_origin(url: str) -> str:
    """从 URL 提取 `scheme://netloc` 格式的 Origin，非法时返回空字符串"""
    if not url or not isinstance(url, str):
        return ""
    parsed = urlparse(url.strip())
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""
