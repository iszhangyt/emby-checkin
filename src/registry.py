"""
签到处理器注册中心

提供装饰器注册机制和处理器获取功能。
"""
import logging
from typing import Type, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .base_handler import BaseSigninHandler

logger = logging.getLogger(__name__)

# 全局处理器注册表
_handler_registry: dict[str, Type["BaseSigninHandler"]] = {}


def register_handler(name: str):
    """
    签到处理器注册装饰器
    
    使用方法:
        @register_handler("lily")
        class LilyHandler(BaseSigninHandler):
            ...
    
    Args:
        name: 处理器名称，需与配置文件中的 handler 字段匹配
    """
    def decorator(cls: Type["BaseSigninHandler"]) -> Type["BaseSigninHandler"]:
        if name in _handler_registry:
            logger.warning(f"处理器 '{name}' 已存在，将被覆盖")
        
        _handler_registry[name] = cls
        logger.debug(f"注册签到处理器: {name} -> {cls.__name__}")
        return cls
    
    return decorator


def get_handler(name: str) -> Optional[Type["BaseSigninHandler"]]:
    """
    获取签到处理器类
    
    Args:
        name: 处理器名称
        
    Returns:
        处理器类，如果不存在则返回 None
    """
    return _handler_registry.get(name)


def list_handlers() -> list[str]:
    """
    列出所有已注册的处理器名称
    
    Returns:
        处理器名称列表
    """
    return list(_handler_registry.keys())


def load_handlers() -> None:
    """
    动态加载所有处理器模块
    
    扫描 handlers 目录下的所有 Python 文件并导入，
    触发 @register_handler 装饰器的执行。
    """
    import importlib
    import pkgutil
    from pathlib import Path
    
    handlers_dir = Path(__file__).parent / "handlers"
    
    if not handlers_dir.exists():
        logger.warning(f"处理器目录不存在: {handlers_dir}")
        return
    
    # 导入 handlers 包
    import src.handlers as handlers_pkg
    
    # 遍历并导入所有模块
    for finder, module_name, is_pkg in pkgutil.iter_modules([str(handlers_dir)]):
        if module_name.startswith("_"):
            continue  # 跳过 __init__ 等
        
        try:
            full_name = f"src.handlers.{module_name}"
            importlib.import_module(full_name)
            logger.debug(f"已加载处理器模块: {full_name}")
        except Exception as e:
            logger.error(f"加载处理器模块 {module_name} 失败: {e}")
    
    logger.info(f"已加载 {len(_handler_registry)} 个签到处理器: {list_handlers()}")
