"""
日志初始化与管理模块

支持两阶段初始化：
1. 启动时先以 INFO 级别初始化基础日志，确保配置加载阶段的日志也能规范输出；
2. 配置加载完成后，按配置调整日志级别并按需挂载文件日志处理器。
"""
import logging
from pathlib import Path

LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# 需要降噪的第三方底层库名称
NOISY_LOGGERS = (
    "pyrogram",
    "httpx",
    "httpcore",
    "urllib3",
)


def setup_logging(level: str = "INFO", log_file: str = "") -> None:
    """
    配置全局日志系统

    Args:
        level: 日志级别字符串（DEBUG/INFO/WARNING/ERROR）
        log_file: 可选日志文件路径；非空时同步输出到该文件
    """
    log_level = getattr(logging, level.upper(), logging.INFO)
    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)

    formatter = logging.Formatter(fmt=LOG_FORMAT, datefmt=LOG_DATE_FORMAT)

    # 清理已有 handler，确保重复调用（如配置加载后二次调整）不产生重复日志
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        handler.close()

    # 控制台输出处理器
    console_handler = logging.StreamHandler()
    console_handler.setLevel(log_level)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    # 可选文件日志处理器
    if log_file:
        file_path = Path(log_file)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(file_path, encoding="utf-8")
        file_handler.setLevel(log_level)
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)

    # 对第三方底层库降噪，避免 DEBUG 模式下网络底层日志刷屏
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
