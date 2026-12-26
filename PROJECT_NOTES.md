# AutoSignin — 项目架构与维护记录

> 此文档记录重构后的框架架构、模块职责与当前活跃服务，便于后续扩展与维护。

## 架构概览（v2.0）

项目已从早期 Emby 专用脚本重构为通用的自动签到框架 `autosignin`（`src/autosignin/`），保持单次执行后退出的轻量调度模式。

### 目录结构

```text
src/autosignin/
├── cli.py                       # CLI 参数与两阶段日志初始化
├── __main__.py                  # python -m autosignin 入口
├── core/
│   ├── config.py                # Pydantic v2 强校验配置模型 + 全局/局部 AI 合并
│   ├── result.py                # CheckinStatus(含 UNKNOWN/NO_HANDLER) / CheckinResult / CheckinReport
│   ├── matcher.py               # 正则判定、积分提取、防空串安全按钮匹配
│   ├── utils.py                 # 跨模块通用纯函数（parse_bool/safe_int/URL 校验与 Origin 提取）
│   ├── http_client.py           # 指数退避重试异步 HTTP 客户端（含按域名清理 Cookie）
│   ├── registry.py              # 服务处理器 & 通知渠道自动扫描注册中心
│   ├── logging.py               # 日志分级与第三方底层库降噪
│   └── engine.py                # 统一调度引擎（账号/服务异常隔离 + TG/HTTP 双通道）
├── clients/
│   └── telegram.py              # TelegramClientWrapper + BotSession（水位线 + 事件驱动 + ClickOutcome）
├── providers/
│   ├── media.py                 # 图片 MIME 魔数识别 + GIF/MP4 帧稳定性掩码暗化合成
│   ├── vision.py                # VisionRecognizer 抽象接口 + OpenAI 兼容实现
│   ├── captcha.py               # CaptchaSolver 多打码商统一抽象与工厂（2captcha / nslsolver）
│   ├── twocaptcha.py            # 2Captcha API v2 异步客户端（TurnstileTaskProxyless / TurnstileTask）
│   └── nslsolver.py             # NSLSolver 异步 HTTP API 客户端（Turnstile / Challenge 求解）
├── notifiers/
│   ├── base.py                  # BaseNotifier 多渠道推送抽象
│   └── telegram.py              # TelegramBotNotifier（HTML 安全转义 + 4096 自动分片 + 重试）
├── flows/
│   ├── base.py                  # BaseCheckinHandler / BaseTelegramHandler / BaseHttpHandler
│   ├── direct_button.py         # 直接按钮签到模板
│   ├── captcha_button.py        # 图/GIF 验证码 + 按钮选择模板
│   ├── captcha_text.py          # 图验证码 + 文本回复模板
│   └── miniapp_api.py           # Telegram Mini App + HTTP API 模板
└── services/
    ├── telegram/                # 当前活跃的 Telegram 签到服务（自动发现）
    │   ├── lily.py
    │   ├── zdz.py
    │   ├── peach.py
    │   ├── nebula.py
    │   ├── zpr.py
    │   ├── zzm.py
    │   ├── bocchi.py
    │   └── iKuuuuVPN.py
    └── http/                    # 独立外部 HTTP/Web 签到服务目录（自动发现）
        ├── lanerc.py
        └── twodfan.py
```

## 当前已迁移的活跃服务

| 处理器名 | 服务名称 | 机器人 | 所属交互模板 | 积分单位 | 所需 AI |
|---|---|---|---|---|---|
| `lily` | Lily Emby | `@lilyembybot` | `DirectButtonFlow` + `/myinfo` 补查 | 金币 | 否（文档：`doc/lily.md`） |
| `zdz` | 终点站 Emby | `@EmbyPublicBot` | `CaptchaButtonFlow` | 积分 | 是（语义分类，不可重试） |
| `peach` | Peach Emby | `@peach_emby_bot` | `CaptchaTextFlow` + 可选账号信息补查 | 积分 | 是（固定 4 位字母数字 OCR，可重试 3 次；文档：`doc/peach.md`） |
| `nebula` | Nebula Emby | `@Nebula_Account_bot` | `MiniAppApiFlow` + Token 会话 + 动作挑战人机验证（hCaptcha / Turnstile） | 积分 | 否（开启受控模式需打码商；文档：`doc/nebula.md`） |
| `zpr` | 纸片人 Emby | `@zpr_emby_bot` | Web API（优先 `/checkin` 令牌 + TMA 双认证） | 纸币 | 否（文档：`doc/zpr.md`） |
| `zzm` | 这只猫 Emby | `@zzmeb_bot` | 双通道组合（Bot 面板算术验证 + Mini App Cookie API） | 猫币 | 否（文档：`doc/zzm.md`） |
| `lanerc` | Lanerc | 外部 HTTP | `BaseHttpHandler`（每日 3 次 × 5 金币，间隔 40s） | 金币 | 否（文档：`doc/lanerc.md`） |
| `2dfan` | 2DFan | 外部 HTTP | `BaseHttpHandler`（HMAC 签名 Cookie 直签 / 账密回退 + `/api/users/{id}` 补查） | 积分 | 否（文档：`doc/2dfan.md`） |
| `bocchi` | 結束バンド Emby | `@Bocchi_the_Roc_bot` | `MiniAppApiFlow` + 通用打码服务（2Captcha / NSLSolver）Turnstile 求解 + 余额/到期补查 | STARRY | 否（`custom_captcha` 时可复用 AI；文档：`doc/bocchi.md`） |
| `iKuuuuVPN` | iKuuuuVPN | `@iKuuuu_VPN_bot` | 直接命令签到（`BaseTelegramHandler`）+ `/traffic` 流量补查 | MB | 否（文档：`doc/iKuuuuVPN.md`） |

> 注：旧版中的 `shrek` 和 `tanhua` 服务已按要求下线移除；原 `tanhua` 的 GIF/MP4 帧稳定性掩码合成算法与防空串选项匹配能力已分别沉淀至 `providers/media.py` 与 `core/matcher.py`，可供后续动态验证码服务直接复用。

## 重构变更记录

- **2026-12-13 (v2.0.0)**：
  - 全面重构为通用自动签到框架 `autosignin`，支持 Telegram 生态为主 + 独立 HTTP/Web 外部服务扩展；
  - 引入 Pydantic v2 强校验配置与全局默认 AI / 局部覆盖机制；
  - 实现 `BotSession` 水位线 + 事件监听 + 轮询兜底机制，根除盲等抓旧消息与兜底假成功问题；
  - 修复按钮清洗空串导致的误匹配漏洞，沉淀通用 GIF 帧合成与图片 MIME 自动检测；
  - 推送层抽象为多渠道 `BaseNotifier`，Telegram 推送改用安全 HTML 转义与 4096 字符自动分片；
  - 建立完整的 `pytest` 单元测试套件覆盖核心底座、4 个活跃服务、外部 HTTP 扩展与异常隔离。
