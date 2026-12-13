# AutoSignin — 通用自动签到框架

高可靠、模块化、可扩展的通用自动签到框架：以 **Telegram 生态**（Bot 面板、图文/动画验证码、Mini App）为主，同时内置**独立外部 HTTP/Web 签到服务**扩展通道，保持**单次执行后干净退出**（适配系统 `cron` / Windows 任务计划程序）。

---

## 核心特性

- **通用化架构**：不再绑定 Emby 专用概念，统一抽象为 Telegram 服务与外部 HTTP 服务，共享调度引擎、结果状态机、汇总报告与多渠道通知。
- **高可靠交互底座**：
  - `BotSession` 基于**消息水位线（watermark）+ 事件监听（新消息/消息编辑）+ 受控轮询兜底**，彻底杜绝盲等 `sleep` 读到历史旧消息的问题；
  - 严禁兜底“假成功”：无法识别机器人响应时明确标记为 `UNKNOWN` 并附带原文片段；
  - 防空串安全验证码匹配：过滤清洗为空的无效按钮，避免误点无关按钮；
  - 内置 GIF/MP4 动态验证码**帧稳定性掩码合成**与图片 MIME 自动识别；
  - 账号级与服务级异常完全隔离，单账号执行完毕立即释放 Pyrogram 连接。
- **双层交互模式设计（开闭原则）**：
  - **底层原语**：`BotSession`、`VisionRecognizer`、`MediaProcessor`、`RetryAsyncClient`、`matcher`；
  - **上层模板基类**：
    1. `DirectButtonFlow`：发指令 →（可选多级菜单）→ 点击按钮直接签到（如 `lily`）
    2. `CaptchaButtonFlow`：图/GIF 验证码 + AI 安全匹配候选按钮（如 `zdz`）
    3. `CaptchaTextFlow`：图验证码 + AI 识别发送文本，支持重试（如 `peach`）
    4. `MiniAppApiFlow`：Telegram Mini App `RequestWebView` 认证 + HTTP API（如 `nebula`）
    5. `BaseHttpHandler`：独立于 Telegram 的外部 HTTP/Web 签到基类
- **安全的多渠道推送**：基于 `BaseNotifier` 自动发现注册，内置 `TelegramBotNotifier` 使用安全转义的 HTML 格式并支持超过 4096 字符自动分片发送。

---

## 快速开始

### 1. 安装依赖（推荐使用 `.venv`）

```bash
# 安装运行依赖
pip install -r requirements.txt

# 可选：以可编辑模式安装本项目（启用 python -m autosignin 与 autosignin 命令）
pip install -e .
```

### 2. 准备配置文件

复制 [config.example.yaml](config.example.yaml) 为 `config.yaml` 并填入你的 Telegram 凭证、AI Key、目标服务和推送 Bot 配置。

### 3. 运行签到

```bash
# 默认读取当前目录 config.yaml，执行所有启用任务后退出
python main.py

# 或使用模块方式运行
python -m autosignin

# 调试常用参数：
python main.py --config config.yaml --account "主账号" --service lily --no-notify
```

### 4. 运行单元测试

```bash
pytest -v
```

---

## 旧版 `config.yaml` → 新版迁移对照表

重构后采用了更清晰、去 Emby 化的通用配置结构，旧版配置字段对应关系如下：

| 旧版字段 | 新版字段 | 说明 |
|---|---|---|
| `telegram.api_id` / `api_hash` | `telegram.api_id` / `api_hash` | 保留不变，新增 `telegram.session_dir`（默认 `./sessions`） |
| `accounts` | `telegram.accounts` | 归入 `telegram` 节点下，与外部服务分离 |
| `accounts[].emby_servers` | `telegram.accounts[].services` | 通用化命名，不再限定为 Emby |
| `emby_servers[].ai`（每服重复写） | 顶层 `ai` + 可选 `services[].options.ai` | 全局默认配置，单服务仅需按需局部覆盖 |
| `notification.enabled` | `notifications.enabled` | 升级为多渠道列表结构 |
| `notification.telegram.bot_token` / `target` | `notifications.channels[].bot_token` / `target`（`type: "telegram"`） | 支持同时配置多个推送渠道 |
| `settings.signin_timeout` | `settings.timeout` | 统一透传至 Telegram / AI / HTTP / 通知推送 |
| `settings.signin_interval` | `settings.interval` | 连续任务间隔（秒） |
| *(无)* | `settings.http_retries` / `settings.log_file` | 新增 HTTP 重试次数与可选文件日志 |
| *(无)* | `external_services` | 新增独立于 Telegram 账号的外部 HTTP 签到服务列表 |

---

## 扩展开发指南

### 新增一个 Telegram 签到服务

在 `src/autosignin/services/telegram/` 下新建一个 `.py` 文件，选择合适的模板基类并加 `@register_service` 装饰器即可自动加载：

```python
from autosignin.core.registry import register_service
from autosignin.flows.direct_button import DirectButtonFlow


@register_service("my_bot", channel="telegram")
class MyBotHandler(DirectButtonFlow):
    points_unit = "积分"
    signin_command = "/start"
    signin_button = "每日签到"
    success_patterns = (r"签到成功",)
    already_signed_patterns = (r"今日已签到",)
```

若遇到全新交互模式（如群组发言签到、算术验证等），直接继承 `BaseTelegramHandler` 并组合使用 `self.session` 与 `self.vision` 即可。

### 新增一个独立外部 HTTP/Web 签到服务

在 `src/autosignin/services/http/` 下新建 `.py` 文件，继承 `BaseHttpHandler` 并指定 `channel="http"`：

```python
from autosignin.core.registry import register_service
from autosignin.core.result import CheckinResult
from autosignin.flows.base import BaseHttpHandler


@register_service("demo_site", channel="http")
class DemoSiteHandler(BaseHttpHandler):
    async def checkin(self) -> CheckinResult:
        url = self.options.get("url", "")
        token = self.options.get("token", "")
        if not url:
            return self.error("缺少 options.url 配置")

        resp = await self.http.post(url, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code == 200:
            return self.success(message="站点签到成功")
        return self.failed(error=f"HTTP {resp.status_code}")
```

随后在 `config.yaml` 的 `external_services` 中配置 `handler: "demo_site"` 即可。

### 新增一个通知推送渠道

在 `src/autosignin/notifiers/` 下新建 `.py` 文件，继承 `BaseNotifier` 并使用 `@register_notifier("webhook")` 注册，配置中添加到 `notifications.channels` 即可生效。
