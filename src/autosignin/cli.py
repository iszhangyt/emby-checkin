"""
命令行入口模块

保持“单次执行后干净退出”的运行方式（适配 cron / Windows 任务计划），
并提供轻量级调试参数：
- --config: 指定配置文件路径（默认 config.yaml）
- --account: 仅运行指定名称的 Telegram 账号
- --service: 仅运行指定服务名或处理器名
- --no-notify: 调试时禁用本次结果推送
"""
import argparse
import asyncio
import logging
import sys
from typing import Optional, Sequence

from .core.config import ConfigError, load_config
from .core.engine import CheckinEngine
from .core.logging import setup_logging


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autosignin",
        description="通用自动签到框架（支持 Telegram 生态与独立 HTTP 服务）",
    )
    parser.add_argument(
        "-c",
        "--config",
        default="config.yaml",
        help="配置文件路径（默认: config.yaml）",
    )
    parser.add_argument(
        "--account",
        default=None,
        help="仅执行指定名称的 Telegram 账号（便于单账号调试）",
    )
    parser.add_argument(
        "--service",
        default=None,
        help="仅执行指定服务名称或处理器名称（便于单服务调试）",
    )
    parser.add_argument(
        "--no-notify",
        action="store_true",
        help="跳过本次执行的通知推送",
    )
    return parser


async def run_cli(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    # 阶段 1：先以默认 INFO 初始化基础日志，确保配置加载日志也能规范输出
    setup_logging(level="INFO")
    logger = logging.getLogger(__name__)

    try:
        config = load_config(args.config)
    except (FileNotFoundError, ConfigError) as exc:
        logger.error("%s", exc)
        return 1

    # 阶段 2：按配置刷新日志级别与可选文件输出
    setup_logging(
        level=config.settings.log_level,
        log_file=config.settings.log_file,
    )

    logger.info("=" * 50)
    logger.info("通用自动签到框架启动")
    logger.info("=" * 50)

    engine = CheckinEngine(config)
    report = await engine.run(
        account_filter=args.account,
        service_filter=args.service,
        send_notifications=not args.no_notify,
    )

    logger.info("=" * 50)
    logger.info("全部任务执行完毕")
    logger.info("=" * 50)
    print(report.to_plain_text())

    return 0


def main(argv: Optional[Sequence[str]] = None) -> None:
    """同步 CLI 入口"""
    exit_code = asyncio.run(run_cli(argv))
    if exit_code != 0:
        sys.exit(exit_code)
