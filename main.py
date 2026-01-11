"""
Emby 自动签到 - 主入口

遍历所有配置的账号和 Emby 服，执行签到并推送结果。
"""
import asyncio
import logging
import sys
from pathlib import Path

# 将 src 目录添加到搜索路径
sys.path.insert(0, str(Path(__file__).parent))

from src.config import load_config, AppConfig, AccountConfig, EmbyServerConfig
from src.telegram_client import TelegramClientWrapper
from src.registry import load_handlers, get_handler
from src.result import SigninReport, SigninStatus, SigninResult
from src.notifier import Notifier


# 配置日志
def setup_logging(level: str = "INFO") -> None:
    """配置日志格式"""
    log_level = getattr(logging, level.upper(), logging.INFO)
    
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    
    # 减少 Pyrogram 的日志输出
    logging.getLogger("pyrogram").setLevel(logging.WARNING)


async def signin_emby(
    client: TelegramClientWrapper,
    server_config: EmbyServerConfig,
    account_name: str,
    timeout: int,
) -> SigninResult:
    """
    对单个 Emby 服执行签到
    
    Args:
        client: Telegram 客户端
        server_config: Emby 服配置
        account_name: 账号名称
        timeout: 超时时间
        
    Returns:
        签到结果
    """
    logger = logging.getLogger(__name__)
    
    handler_name = server_config.handler
    handler_class = get_handler(handler_name)
    
    if not handler_class:
        logger.warning(f"未找到签到处理器: {handler_name}")
        return SigninResult(
            status=SigninStatus.NO_HANDLER,
            emby_name=server_config.name,
            account_name=account_name,
            error=f"未找到处理器: {handler_name}",
        )
    
    # 创建处理器实例
    handler = handler_class(
        client=client,
        server_config=server_config,
        account_name=account_name,
        timeout=timeout,
    )
    
    logger.info(f"开始签到: {server_config.name} (@{server_config.bot_username})")
    
    try:
        result = await handler.signin()
        
        if result.is_success:
            logger.info(f"签到成功: {server_config.name}")
        else:
            logger.warning(f"签到失败: {server_config.name} - {result.error or result.message}")
        
        return result
        
    except Exception as e:
        logger.exception(f"签到异常: {server_config.name}")
        return SigninResult(
            status=SigninStatus.ERROR,
            emby_name=server_config.name,
            account_name=account_name,
            error=str(e),
        )


async def process_account(
    config: AppConfig,
    account: AccountConfig,
    report: SigninReport,
) -> TelegramClientWrapper:
    """
    处理单个账号的所有签到任务
    
    Args:
        config: 应用配置
        account: 账号配置
        report: 签到报告（用于添加结果）
        
    Returns:
        已启动的 Telegram 客户端（供后续推送使用）
    """
    logger = logging.getLogger(__name__)
    
    logger.info(f"处理账号: {account.name} ({account.phone})")
    
    # 创建并启动客户端
    client = TelegramClientWrapper(
        session_name=account.session_name,
        api_id=config.telegram.api_id,
        api_hash=config.telegram.api_hash,
        phone=account.phone,
    )
    
    await client.start()
    
    # 遍历 Emby 服执行签到
    for server in account.emby_servers:
        if not server.enabled:
            logger.info(f"跳过已禁用的 Emby 服: {server.name}")
            continue
        
        result = await signin_emby(
            client=client,
            server_config=server,
            account_name=account.name,
            timeout=config.settings.signin_timeout,
        )
        
        report.add_result(result)
        
        # 签到间隔
        if config.settings.signin_interval > 0:
            await asyncio.sleep(config.settings.signin_interval)
    
    return client


async def main() -> None:
    """主函数"""
    logger = logging.getLogger(__name__)
    
    # 加载配置
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"错误: {e}")
        sys.exit(1)
    except ValueError as e:
        print(f"配置错误: {e}")
        sys.exit(1)
    
    # 配置日志
    setup_logging(config.settings.log_level)
    
    logger.info("=" * 50)
    logger.info("Emby 自动签到启动")
    logger.info("=" * 50)
    
    # 加载签到处理器
    load_handlers()
    
    # 创建签到报告
    report = SigninReport()
    
    # 保存客户端用于推送
    clients: dict[str, TelegramClientWrapper] = {}
    
    try:
        # 处理每个账号
        for account in config.accounts:
            client = await process_account(config, account, report)
            clients[account.name] = client
        
        # 完成报告
        report.finalize()
        
        # 推送结果
        if config.notification.enabled and report.results:
            notifier_account = config.notification.use_account
            
            if notifier_account in clients:
                notifier_client = clients[notifier_account]
            elif clients:
                # 使用第一个可用的客户端
                notifier_client = next(iter(clients.values()))
            else:
                logger.warning("没有可用的客户端发送推送")
                notifier_client = None
            
            if notifier_client:
                notifier = Notifier(config.notification, notifier_client)
                await notifier.send_report(report)
        
        # 打印报告
        logger.info("")
        logger.info("=" * 50)
        logger.info("签到完成")
        logger.info("=" * 50)
        print(report.to_message())
        
    finally:
        # 关闭所有客户端
        for client in clients.values():
            await client.stop()


if __name__ == "__main__":
    asyncio.run(main())
