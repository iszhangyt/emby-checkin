"""
配置加载与校验模块

基于 Pydantic v2 对通用 YAML 配置文件进行强类型解析与严格校验，
支持全局默认 AI 配置以及单服务级别局部覆盖。
"""
import logging
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .utils import is_valid_http_url

logger = logging.getLogger(__name__)


class ConfigError(ValueError):
    """配置解析或校验错误"""


class SettingsConfig(BaseModel):
    """全局运行参数"""

    timeout: int = Field(default=30, ge=1, le=300, description="单次操作默认超时时间（秒）")
    interval: float = Field(default=3.0, ge=0.0, le=300.0, description="任务执行间隔（秒）")
    http_retries: int = Field(default=2, ge=0, le=10, description="HTTP/AI/通知临时故障重试次数")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO", description="日志输出级别"
    )
    log_file: str = Field(default="", description="可选日志文件路径")

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class AIConfig(BaseModel):
    """AI 视觉识别配置（支持 OpenAI 兼容接口）"""

    api_key: str = Field(default="", description="API 密钥")
    api_base: str = Field(default="https://api.openai.com/v1", description="API 基础地址")
    model: str = Field(default="gpt-4o-mini", description="视觉模型名称")
    timeout: Optional[int] = Field(default=None, ge=1, le=300, description="AI 请求超时时间（秒）")

    @field_validator("api_base", mode="before")
    @classmethod
    def _normalize_api_base(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().rstrip("/")
        return value

    def merge_override(self, override: Optional[dict[str, Any]]) -> "AIConfig":
        """
        将单服务级局部配置合并到当前全局 AI 配置上

        Args:
            override: 单服务 options.ai 中的覆盖字典

        Returns:
            合并后的新 AIConfig 对象
        """
        if not override:
            return self
        if not isinstance(override, dict):
            raise ConfigError("服务配置中的 options.ai 必须是字典映射类型")

        merged = self.model_dump()
        for key, value in override.items():
            if value is not None:
                merged[key] = value
        try:
            return AIConfig.model_validate(merged)
        except ValidationError as exc:
            raise ConfigError(_format_validation_error(exc)) from exc

    def effective_timeout(self, fallback_timeout: int) -> int:
        """获取实际生效的超时时间"""
        return self.timeout if self.timeout is not None else fallback_timeout


_CAPTCHA_DEFAULT_URLS: dict[str, str] = {
    "2captcha": "https://api.2captcha.com",
    "nslsolver": "https://api.nslsolver.com",
}


class CaptchaSolverConfig(BaseModel):
    """通用打码服务配置（支持多厂商：2captcha / nslsolver，支持全局默认 + 单服务局部覆盖）"""

    provider: Literal["2captcha", "nslsolver"] = Field(
        default="2captcha", description="打码服务提供商（2captcha | nslsolver）"
    )
    api_key: str = Field(default="", description="打码平台 API 密钥")
    base_url: str = Field(default="", description="可选自定义 API 基址（留空自动使用该平台官方默认地址）")
    timeout: int = Field(default=120, ge=5, le=300, description="单次求解总超时时间（秒）")
    poll_interval: float = Field(
        default=5.0, ge=0.5, le=30.0, description="异步轮询平台（如 2Captcha）的轮询间隔（秒）"
    )
    max_retries: int = Field(default=2, ge=0, le=5, description="遇到队列满/频控/临时故障时的最大重试次数")
    proxy: str = Field(default="", description="可选代理地址（如 http://user:pass@host:port 或 socks5://host:port）")

    @field_validator("provider", mode="before")
    @classmethod
    def _normalize_provider(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip().lower()
            aliases = {"twocaptcha": "2captcha", "2cap": "2captcha", "nsl": "nslsolver"}
            return aliases.get(cleaned, cleaned)
        return value

    @field_validator("api_key", "proxy", mode="before")
    @classmethod
    def _strip_fields(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("base_url", mode="before")
    @classmethod
    def _normalize_base_url(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip().rstrip("/")
            if not cleaned:
                return ""
            for suffix in ("/createTask", "/getTaskResult", "/getBalance", "/solve"):
                if cleaned.endswith(suffix):
                    cleaned = cleaned[: -len(suffix)]
                    break
            if not is_valid_http_url(cleaned):
                raise ValueError("captcha.base_url 必须是包含协议与主机名的有效 HTTP/HTTPS URL")
            return cleaned
        return value

    def effective_base_url(self) -> str:
        """获取实际生效的 API 基址（未显式配置时返回对应厂商默认地址）"""
        if self.base_url:
            return self.base_url
        return _CAPTCHA_DEFAULT_URLS[self.provider]

    def merge_override(self, override: Any) -> "CaptchaSolverConfig":
        """
        将单服务级 options.captcha 合并到当前全局配置上

        支持两种写法：
        1. 字符串简写：视为覆盖 api_key；
        2. 字典映射：覆盖 provider / api_key / base_url / timeout / poll_interval / max_retries / proxy。
        """
        if override is None or (isinstance(override, str) and not override.strip()):
            return self
        if isinstance(override, str):
            override_dict: dict[str, Any] = {"api_key": override.strip()}
        elif isinstance(override, dict):
            override_dict = dict(override)
        else:
            raise ConfigError("服务配置中的 options.captcha 必须是字符串（API Key）或字典映射类型")

        merged = self.model_dump()
        # 若局部覆盖切换了 provider 且未显式指定新的 base_url，清空继承自旧厂商的 base_url 防止错配
        if "provider" in override_dict and override_dict["provider"] is not None and "base_url" not in override_dict:
            merged["base_url"] = ""
        for key, value in override_dict.items():
            if value is not None:
                merged[key] = value
        try:
            return CaptchaSolverConfig.model_validate(merged)
        except ValidationError as exc:
            raise ConfigError(_format_validation_error(exc)) from exc


class NSLSolverConfig(BaseModel):
    """NSLSolver 打码服务配置（向后兼容旧顶层 nslsolver 配置段）"""

    api_key: str = Field(default="", description="NSLSolver API 密钥 (X-API-Key)")
    base_url: str = Field(default="https://api.nslsolver.com", description="API 基础地址")
    timeout: int = Field(default=120, ge=5, le=300, description="单次求解超时时间（秒）")
    max_retries: int = Field(default=2, ge=0, le=5, description="遇到 429/503/传输异常时的最大重试次数")
    proxy: str = Field(default="", description="可选代理地址（仅 challenge 全页盾模式需要）")

    @field_validator("api_key", "proxy", mode="before")
    @classmethod
    def _strip_fields(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("base_url", mode="before")
    @classmethod
    def _normalize_base_url(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip().rstrip("/")
            if not cleaned:
                return "https://api.nslsolver.com"
            if cleaned.endswith("/solve"):
                cleaned = cleaned[: -len("/solve")]
            if not is_valid_http_url(cleaned):
                raise ValueError("nslsolver.base_url 必须是包含协议与主机名的有效 HTTP/HTTPS URL")
            return cleaned
        return value

    def merge_override(self, override: Any) -> "NSLSolverConfig":
        """将单服务级 options.nslsolver 合并到当前全局配置上"""
        if override is None or (isinstance(override, str) and not override.strip()):
            return self
        if isinstance(override, str):
            override_dict: dict[str, Any] = {"api_key": override.strip()}
        elif isinstance(override, dict):
            override_dict = override
        else:
            raise ConfigError("服务配置中的 options.nslsolver 必须是字符串（API Key）或字典映射类型")

        merged = self.model_dump()
        for key, value in override_dict.items():
            if value is not None:
                merged[key] = value
        try:
            return NSLSolverConfig.model_validate(merged)
        except ValidationError as exc:
            raise ConfigError(_format_validation_error(exc)) from exc

    def to_captcha_config(self) -> CaptchaSolverConfig:
        """转换为统一的 CaptchaSolverConfig"""
        return CaptchaSolverConfig(
            provider="nslsolver",
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.timeout,
            max_retries=self.max_retries,
            proxy=self.proxy,
        )


class TelegramServiceConfig(BaseModel):
    """单个 Telegram 签到服务配置"""

    name: str = Field(min_length=1, description="服务显示名称")
    handler: str = Field(min_length=1, description="处理器注册名")
    bot_username: str = Field(min_length=1, description="目标机器人用户名")
    enabled: bool = Field(default=True, description="是否启用")
    options: dict[str, Any] = Field(default_factory=dict, description="服务专属扩展参数")

    @field_validator("bot_username", mode="before")
    @classmethod
    def _strip_at_prefix(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lstrip("@")
        return value

    @field_validator("name", "handler", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value


class TelegramAccountConfig(BaseModel):
    """单个 Telegram 账号配置"""

    name: str = Field(min_length=1, description="账号显示名称")
    phone: str = Field(default="", description="手机号（首次创建 session 时需要）")
    session_name: str = Field(min_length=1, description="Pyrogram session 文件名")
    enabled: bool = Field(default=True, description="是否启用该账号")
    services: list[TelegramServiceConfig] = Field(default_factory=list, description="该账号下的签到服务")

    @field_validator("name", "session_name", "phone", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value


class TelegramConfig(BaseModel):
    """Telegram 生态配置"""

    api_id: int = Field(default=0, ge=0, description="Telegram API ID")
    api_hash: str = Field(default="", description="Telegram API Hash")
    session_dir: str = Field(default="./sessions", min_length=1, description="会话文件目录")
    accounts: list[TelegramAccountConfig] = Field(default_factory=list, description="账号列表")

    @field_validator("api_hash", "session_dir", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @model_validator(mode="after")
    def _validate_credentials_when_needed(self) -> "TelegramConfig":
        has_enabled_account = any(acc.enabled for acc in self.accounts)
        if has_enabled_account and (self.api_id <= 0 or not self.api_hash):
            raise ValueError("已启用 Telegram 账号时，必须填写有效的 telegram.api_id 和 telegram.api_hash")
        return self


class ExternalServiceConfig(BaseModel):
    """独立外部 HTTP/Web 签到服务配置（不依赖 Telegram 账号）"""

    name: str = Field(min_length=1, description="服务显示名称")
    handler: str = Field(min_length=1, description="处理器注册名")
    enabled: bool = Field(default=True, description="是否启用")
    options: dict[str, Any] = Field(default_factory=dict, description="服务专属参数（如 URL、Token、Cookie）")

    @field_validator("name", "handler", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value


class NotificationChannelConfig(BaseModel):
    """单个通知推送渠道配置（允许按渠道类型携带扩展字段）"""

    model_config = ConfigDict(extra="allow")

    type: str = Field(min_length=1, description="通知渠道类型，如 telegram")
    enabled: bool = Field(default=True, description="是否启用该渠道")

    @field_validator("type", mode="before")
    @classmethod
    def _normalize_type(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    def get_option(self, key: str, default: Any = None) -> Any:
        """读取渠道专属扩展配置项"""
        if self.model_extra and key in self.model_extra:
            return self.model_extra[key]
        return default


class NotificationsConfig(BaseModel):
    """多渠道通知总配置"""

    enabled: bool = Field(default=True, description="是否启用通知推送")
    channels: list[NotificationChannelConfig] = Field(default_factory=list, description="推送渠道列表")


class AppConfig(BaseModel):
    """应用完整配置模型"""

    settings: SettingsConfig = Field(default_factory=SettingsConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    captcha: CaptchaSolverConfig = Field(default_factory=CaptchaSolverConfig)
    nslsolver: NSLSolverConfig = Field(default_factory=NSLSolverConfig)
    telegram: Optional[TelegramConfig] = Field(default=None)
    external_services: list[ExternalServiceConfig] = Field(default_factory=list)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)

    @model_validator(mode="after")
    def _validate_has_any_task(self) -> "AppConfig":
        has_tg_accounts = bool(self.telegram and self.telegram.accounts)
        has_external = bool(self.external_services)
        if not has_tg_accounts and not has_external:
            raise ValueError("配置文件中至少需要配置一个 Telegram 账号或一个外部签到服务")

        # 启动阶段即预校验所有服务的 options.ai / options.captcha / options.nslsolver 局部覆盖
        if self.telegram:
            for account in self.telegram.accounts:
                for service in account.services:
                    if "ai" in service.options and service.options["ai"] is not None:
                        self.ai.merge_override(service.options["ai"])
                    if "captcha" in service.options and service.options["captcha"] is not None:
                        self.captcha.merge_override(service.options["captcha"])
                    if "nslsolver" in service.options and service.options["nslsolver"] is not None:
                        self.nslsolver.merge_override(service.options["nslsolver"])
        for ext_service in self.external_services:
            if "captcha" in ext_service.options and ext_service.options["captcha"] is not None:
                self.captcha.merge_override(ext_service.options["captcha"])
            if "nslsolver" in ext_service.options and ext_service.options["nslsolver"] is not None:
                self.nslsolver.merge_override(ext_service.options["nslsolver"])
        return self

    def resolve_ai_config(self, service_options: dict[str, Any]) -> AIConfig:
        """
        解析单个服务最终生效的 AI 配置（全局默认 + 局部覆盖）
        """
        override = service_options.get("ai")
        return self.ai.merge_override(override)

    def resolve_nslsolver_config(self, service_options: dict[str, Any]) -> NSLSolverConfig:
        """
        解析单个服务最终生效的 NSLSolver 配置（兼容旧配置写法）
        """
        override = service_options.get("nslsolver")
        return self.nslsolver.merge_override(override)

    def resolve_captcha_config(self, service_options: dict[str, Any]) -> CaptchaSolverConfig:
        """
        解析单个服务最终生效的统一打码服务配置

        优先级：
        1. 单服务 options.captcha（合并到顶层 captcha）
        2. 单服务 options.nslsolver（兼容旧写法，合并到顶层 nslsolver）
        3. 顶层 captcha（若已配置 api_key）
        4. 顶层 nslsolver（兼容旧写法，若已配置 api_key）
        """
        raw_captcha = service_options.get("captcha")
        if raw_captcha is not None and not (isinstance(raw_captcha, str) and not raw_captcha.strip()):
            return self.captcha.merge_override(raw_captcha)
        raw_nsl = service_options.get("nslsolver")
        if raw_nsl is not None and not (isinstance(raw_nsl, str) and not raw_nsl.strip()):
            return self.nslsolver.merge_override(raw_nsl).to_captcha_config()
        if self.captcha.api_key:
            return self.captcha
        if self.nslsolver.api_key:
            return self.nslsolver.to_captcha_config()
        return self.captcha


def _format_validation_error(exc: ValidationError) -> str:
    """将 Pydantic 校验异常整理为清晰的中文提示"""
    lines = ["配置文件校验失败："]
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ())) or "<root>"
        msg = err.get("msg", "参数无效")
        lines.append(f"  - [{loc}] {msg}")
    return "\n".join(lines)


def load_config(config_path: str | Path = "config.yaml") -> AppConfig:
    """
    从 YAML 文件加载并校验应用配置

    Args:
        config_path: 配置文件路径，默认为 config.yaml

    Returns:
        校验通过的 AppConfig 对象

    Raises:
        FileNotFoundError: 配置文件不存在
        ConfigError: YAML 语法错误或字段校验失败
    """
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(
            f"配置文件 {path} 不存在。请复制 config.example.yaml 为 {path.name} 并填写配置。"
        )

    logger.info("正在加载配置文件: %s", path)

    try:
        raw_text = path.read_text(encoding="utf-8")
        raw_data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML 语法解析失败: {exc}") from exc

    if raw_data is None:
        raise ConfigError(f"配置文件 {path} 为空，请填写有效配置。")
    if not isinstance(raw_data, dict):
        raise ConfigError(f"配置文件 {path} 顶层结构必须是键值映射（YAML 字典）。")

    try:
        return AppConfig.model_validate(raw_data)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(exc)) from exc
