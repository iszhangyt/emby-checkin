"""
服务处理器与通知渠道注册中心

提供装饰器注册与基于 pkgutil 的自动模块发现机制：
- 服务处理器按通道区分（telegram / http），新增或删除服务仅需增删单个文件；
- 通知渠道按 type 注册，新增推送方式无需改动核心引擎。
"""
import importlib
import logging
import pkgutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Optional, Type

if TYPE_CHECKING:
    from ..flows.base import BaseCheckinHandler
    from ..notifiers.base import BaseNotifier

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RegisteredService:
    """已注册的服务处理器元数据"""

    name: str
    channel: str
    handler_cls: Type["BaseCheckinHandler"]


_service_registry: dict[str, RegisteredService] = {}
_notifier_registry: dict[str, Type["BaseNotifier"]] = {}
_discovered = False


def register_service(
    name: str,
    *,
    channel: str = "telegram",
) -> Callable[[Type["BaseCheckinHandler"]], Type["BaseCheckinHandler"]]:
    """
    签到服务处理器注册装饰器

    Args:
        name: 服务处理器唯一名称，与配置文件中的 handler 字段对应
        channel: 所属通道类型（"telegram" 或 "http"）
    """
    normalized_name = name.strip()
    normalized_channel = channel.strip().lower()

    def decorator(cls: Type["BaseCheckinHandler"]) -> Type["BaseCheckinHandler"]:
        if normalized_name in _service_registry:
            logger.warning("服务处理器 '%s' 已存在，将被 %s 覆盖", normalized_name, cls.__name__)
        _service_registry[normalized_name] = RegisteredService(
            name=normalized_name,
            channel=normalized_channel,
            handler_cls=cls,
        )
        logger.debug(
            "已注册服务处理器: %s (channel=%s) -> %s",
            normalized_name,
            normalized_channel,
            cls.__name__,
        )
        return cls

    return decorator


def register_notifier(
    channel_type: str,
) -> Callable[[Type["BaseNotifier"]], Type["BaseNotifier"]]:
    """
    通知推送渠道注册装饰器

    Args:
        channel_type: 渠道类型名，如 "telegram"、"webhook"
    """
    normalized_type = channel_type.strip().lower()

    def decorator(cls: Type["BaseNotifier"]) -> Type["BaseNotifier"]:
        if normalized_type in _notifier_registry:
            logger.warning("通知渠道 '%s' 已存在，将被 %s 覆盖", normalized_type, cls.__name__)
        _notifier_registry[normalized_type] = cls
        logger.debug("已注册通知渠道: %s -> %s", normalized_type, cls.__name__)
        return cls

    return decorator


def get_service_entry(name: str) -> Optional[RegisteredService]:
    """按名称获取已注册服务元数据"""
    return _service_registry.get(name.strip())


def get_service_handler(
    name: str,
    *,
    expected_channel: Optional[str] = None,
) -> Optional[Type["BaseCheckinHandler"]]:
    """
    按名称获取服务处理器类，可选校验通道是否匹配
    """
    entry = get_service_entry(name)
    if entry is None:
        return None
    if expected_channel and entry.channel != expected_channel.lower():
        logger.warning(
            "处理器 '%s' 属于通道 '%s'，与当前期望通道 '%s' 不匹配",
            name,
            entry.channel,
            expected_channel,
        )
        return None
    return entry.handler_cls


def list_service_handlers(channel: Optional[str] = None) -> list[str]:
    """列出已注册的服务处理器名称"""
    if channel is None:
        return sorted(_service_registry.keys())
    target_channel = channel.lower()
    return sorted(
        name for name, entry in _service_registry.items() if entry.channel == target_channel
    )


def get_notifier_class(channel_type: str) -> Optional[Type["BaseNotifier"]]:
    """按渠道类型获取通知推送器类"""
    return _notifier_registry.get(channel_type.strip().lower())


def list_notifiers() -> list[str]:
    """列出已注册的通知渠道类型"""
    return sorted(_notifier_registry.keys())


def _import_package_modules(package_name: str) -> None:
    """自动导入指定包下的全部非私有子模块"""
    try:
        package = importlib.import_module(package_name)
    except ModuleNotFoundError:
        logger.debug("插件包不存在，跳过扫描: %s", package_name)
        return

    package_paths = getattr(package, "__path__", None)
    if not package_paths:
        return

    for _, module_name, _ in pkgutil.iter_modules(package_paths):
        if module_name.startswith("_"):
            continue
        full_name = f"{package_name}.{module_name}"
        try:
            importlib.import_module(full_name)
            logger.debug("已加载插件模块: %s", full_name)
        except Exception as exc:
            logger.error("加载插件模块 %s 失败: %s", full_name, exc)


def discover_plugins(force: bool = False) -> None:
    """
    自动扫描并加载所有服务处理器与通知渠道插件

    Args:
        force: 是否忽略已扫描标记强制重新扫描
    """
    global _discovered
    if _discovered and not force:
        return

    for package_name in (
        "autosignin.services.telegram",
        "autosignin.services.http",
        "autosignin.notifiers",
    ):
        _import_package_modules(package_name)

    _discovered = True
    logger.info(
        "插件加载完成 | 服务处理器(%d): %s | 通知渠道(%d): %s",
        len(_service_registry),
        list_service_handlers(),
        len(_notifier_registry),
        list_notifiers(),
    )
