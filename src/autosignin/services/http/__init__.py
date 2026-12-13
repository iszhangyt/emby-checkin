"""
独立外部 HTTP/Web 签到服务目录（不依赖 Telegram 账号）

新增外部 HTTP 签到服务示例：
    from autosignin.core.registry import register_service
    from autosignin.core.result import CheckinResult
    from autosignin.flows.base import BaseHttpHandler

    @register_service("demo_site", channel="http")
    class DemoSiteHandler(BaseHttpHandler):
        async def checkin(self) -> CheckinResult:
            resp = await self.http.post(self.options["url"], headers=...)
            ...

将文件放入本目录并在 config.yaml 的 external_services 中启用即可自动生效。
"""
