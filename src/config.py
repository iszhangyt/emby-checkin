"""
配置加载模块

从 YAML 文件加载配置并解析为数据类。
"""
import logging
from dataclasses import dataclass, field
from pathlib import Path

import yaml


logger = logging.getLogger(__name__)


@dataclass
class EmbyServerConfig:
    """单个 Emby 服配置"""
    name: str                    # Emby 服名称
    handler: str                 # 签到处理器名
    bot_username: str            # 签到机器人用户名
    enabled: bool = True         # 是否启用
    extra: dict = field(default_factory=dict)  # 额外配置（供处理器使用）


@dataclass
class AccountConfig:
    """Telegram 账号配置"""
    name: str                              # 账号名称（用于日志）
    phone: str                             # 手机号
    session_name: str                      # 会话文件名
    enabled: bool = True                   # 是否启用该账号
    emby_servers: list[EmbyServerConfig] = field(default_factory=list)


@dataclass
class TelegramConfig:
    """Telegram API 配置"""
    api_id: int
    api_hash: str


@dataclass
class NotificationConfig:
    """通知推送配置"""
    enabled: bool = True
    method: str = "telegram"
    bot_token: str = ""          # Bot Token（使用机器人发送推送）
    target: str = ""             # 推送目标（用户 ID 或群组 ID）


@dataclass
class SettingsConfig:
    """其他设置"""
    signin_timeout: int = 30     # 签到超时时间（秒）
    signin_interval: int = 3     # 签到间隔时间（秒）
    log_level: str = "INFO"


@dataclass
class AppConfig:
    """应用完整配置"""
    telegram: TelegramConfig
    accounts: list[AccountConfig]
    notification: NotificationConfig
    settings: SettingsConfig


def load_config(config_path: str | Path = "config.yaml") -> AppConfig:
    """
    加载配置文件
    
    Args:
        config_path: 配置文件路径，默认为 config.yaml
        
    Returns:
        AppConfig: 解析后的配置对象
        
    Raises:
        FileNotFoundError: 配置文件不存在
        ValueError: 配置格式错误
    """
    config_path = Path(config_path)
    
    if not config_path.exists():
        raise FileNotFoundError(
            f"配置文件 {config_path} 不存在。\n"
            f"请复制 config.example.yaml 为 config.yaml 并填写你的配置。"
        )
    
    logger.info(f"正在加载配置文件: {config_path}")
    
    with open(config_path, "r", encoding="utf-8") as f:
        raw_config = yaml.safe_load(f)
    
    # 解析 Telegram API 配置
    tg_raw = raw_config.get("telegram", {})
    telegram = TelegramConfig(
        api_id=int(tg_raw.get("api_id", 0)),
        api_hash=str(tg_raw.get("api_hash", "")),
    )
    
    if not telegram.api_id or not telegram.api_hash:
        raise ValueError("请在配置文件中填写 telegram.api_id 和 telegram.api_hash")
    
    # 解析账号配置
    accounts = []
    for acc_raw in raw_config.get("accounts", []):
        emby_servers = []
        for srv_raw in acc_raw.get("emby_servers", []):
            # 提取已知字段外的额外配置
            extra = {k: v for k, v in srv_raw.items() 
                     if k not in ("name", "handler", "bot_username", "enabled")}
            
            emby_servers.append(EmbyServerConfig(
                name=srv_raw.get("name", "Unknown"),
                handler=srv_raw.get("handler", ""),
                bot_username=srv_raw.get("bot_username", ""),
                enabled=srv_raw.get("enabled", True),
                extra=extra,
            ))
        
        accounts.append(AccountConfig(
            name=acc_raw.get("name", "Unknown"),
            phone=acc_raw.get("phone", ""),
            session_name=acc_raw.get("session_name", "session"),
            enabled=acc_raw.get("enabled", True),
            emby_servers=emby_servers,
        ))
    
    if not accounts:
        raise ValueError("请在配置文件中至少配置一个账号")
    
    # 解析通知配置
    notif_raw = raw_config.get("notification", {})
    tg_notif = notif_raw.get("telegram", {})
    notification = NotificationConfig(
        enabled=notif_raw.get("enabled", True),
        method=notif_raw.get("method", "telegram"),
        bot_token=tg_notif.get("bot_token", ""),
        target=str(tg_notif.get("target", "")),
    )
    
    # 解析其他设置
    settings_raw = raw_config.get("settings", {})
    settings = SettingsConfig(
        signin_timeout=settings_raw.get("signin_timeout", 30),
        signin_interval=settings_raw.get("signin_interval", 3),
        log_level=settings_raw.get("log_level", "INFO"),
    )
    
    return AppConfig(
        telegram=telegram,
        accounts=accounts,
        notification=notification,
        settings=settings,
    )
