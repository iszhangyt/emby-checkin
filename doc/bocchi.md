# 結束バンド（Bocchi）Emby 签到服务文档

## 1. 基本信息

| 项目 | 值 |
|---|---|
| 服务名称 | 結束バンド Emby（PiliPili X 結束バンド / Live House 管理平台） |
| 处理器注册名 (`handler`) | `bocchi` |
| 机器人用户名 | `@Bocchi_the_Roc_bot` |
| 机器人简介 | `安卓手机，安卓电脑，安卓人` |
| Mini App / API 基址 | `https://mambo-hachimi.biliblili.uk`（Mini App 路径 `/telegram-miniapp`，API 前缀 `/api`） |
| 所属交互模式 | Telegram Mini App 认证 + HTTP API + Cloudflare Turnstile v2（`MiniAppApiFlow`） |
| 人机验证方案 | **通用打码抽象层（`CaptchaSolver`）**：支持 **2Captcha API v2**（推荐，`TurnstileTaskProxyless` / `TurnstileTask`）与 **NSLSolver API**，全部原生异步 `httpx` 实现，零额外 SDK 依赖 |
| 是否需要 AI | 默认否（仅当站点将 `checkin` 切换为 `custom_captcha` 时复用框架 `VisionRecognizer`） |
| 积分单位 | `STARRY`（支持两位小数，前端默认兜底文案 `RCoin`，实测由后端下发 `STARRY`） |
| 签到奖励区间 | `0.9 ~ 5 STARRY`（来自 `GET /api/settings/site/public`：`signInMinAmount` / `signInMaxAmount`） |
| 探测与更新日期 | 2026-12-14 完成全链路现网实测闭环；2026-12-23 抽象统一 `CaptchaSolver` 能力层并接入 2Captcha API v2 与 NSLSolver |

---

## 2. 官方命令与功能说明

通过 `users.GetFullUser` 读取到的官方注册命令与实测/历史效果如下：

| 入口 / 命令 | 官方描述 | 实测响应方式与效果 | 安全等级 |
|---|---|---|---|
| `/start` | `开始使用机器人 - 私聊使用` | 返回欢迎面板（含 Telegram ID、上次登录 IP/时间、当前 `STARRY` 余额、会员等级、账号角色），无内联按钮（来源：历史消息） | 安全只读 |
| `/sign` | `签到功能 - 私聊使用` | 返回当前 `STARRY` 余额 + 1 个 `web_app` 内联按钮 `打开小程序签到`（`https://mambo-hachimi.biliblili.uk/telegram-miniapp`）（来源：历史消息） | 安全入口 |
| `/coin` | `查询余额 - 私聊/群组使用` | 返回用户、当前 `STARRY` 余额、注册时间、会员等级、账号角色，无按钮（来源：历史消息） | 安全只读 |
| `/notification` | `通知设置 - 私聊使用` | 返回 Telegram / 网页 / 邮件三项通知开关状态，无按钮（来源：现场实测） | 安全只读 |
| `/assistant` | `打开观影助手 - 私聊使用` | 返回观影助手引导文案 + 1 个 `web_app` 按钮 `打开观影助手`（`https://mambo-hachimi.biliblili.uk/telegram-miniapp#assistant`）（来源：历史消息） | 安全入口 |
| `/ping` | `测试机器人 - 群组使用` | 群组探活命令，私聊未触发 | 仅群组 |
| `/detail` | `查看用户详细信息 - 群组使用(管理员)` | 管理员命令，未触发 | 仅管理员 |
| `RequestWebView` | Mini App 静默鉴权 | 无需发送 `/sign`，直接以 `url="https://mambo-hachimi.biliblili.uk/telegram-miniapp"`（`from_bot_menu=False`）即可获取有效的 `tgWebAppData`（`initData`） | **签到核心入口（不产生聊天未读）** |

> **关键现网行为特征**：
> 1. 站点前端受 WAF 规则保护：**默认 `python-httpx` UA 访问 `/`、`/telegram-miniapp`、`/api/*` 均会返回 HTTP 403 自定义拦截页（`<title>访问已被拦截</title>`，`cf-mitigated=None`）**；携带标准桌面浏览器 `User-Agent` 后全部直连返回 HTTP 200，日常查询**无需**调用打码服务；
> 2. `Bot` 的 `menu_button` 为 `None`，调用 `RequestWebView` 时设置 `from_bot_menu=False` 即可拿到有效 `tgWebAppData`；
> 3. 经现网签到实测确认，签到成功后 `@Bocchi_the_Roc_bot` **不会**主动向 Telegram 私聊推送通知消息，因此处理器保持 `mark_read_on_finish = False`。

---

## 3. 面板结构、按钮与 API 地图

### 3.1 `/sign` 回复面板（来源：历史消息，已脱敏）

- **文本结构**：
  ```text
  💰 您当前的积分余额：252.93 STARRY
  ```
- **内联按钮清单**：

| 行/列 | 按钮文案 | 类型 | 目标 URL | 备注 |
|---|---|---|---|---|
| 0, 0 | `📱 打开小程序签到` | `web_app` | `https://mambo-hachimi.biliblili.uk/telegram-miniapp` | 打开 Mini App 签到页面 |

### 3.2 Mini App 核心 API 地图（`https://mambo-hachimi.biliblili.uk`）

| 方法 | 路径 | 鉴权方式 | 用途与安全级别 |
|---|---|---|---|
| `GET` | `/api/settings/site/public` | 无需鉴权 | 站点公共配置（`signInEnabled`、`currencyUnit`、`signInMinAmount`、`signInMaxAmount`）（安全只读） |
| `GET` | `/api/settings/verification/public` | 无需鉴权 | 全站各动作人机验证策略（`checkin.type`、`checkin.enabled`、`checkin.siteKey` 等）（安全只读） |
| `GET` | `/api/telegram-miniapp/checkin/status` | Header `X-Telegram-Init-Data` | 查询今日是否已签到、今日奖励、货币单位及签到时间 `checkInTime`（安全只读） |
| `POST` | `/api/telegram-miniapp/auth` | Body `{"telegramId", "initData"}` | 获取用户信息（`user.rCoin` 余额、`membership` 会员等级与 `privileges.featureCheckIn`、JWT `token`）（安全只读） |
| `POST` | `/api/telegram-miniapp/emby-accounts` | Body `{"telegramId", "initData"}` | 查询绑定的 Emby 服务器账号列表（`name`、`isActive`、`activateTo`、`status`）（安全只读） |
| `POST` | `/api/telegram-miniapp/checkin` | Header `X-Telegram-Init-Data`，Body `{"verificationToken"}` | **执行每日签到**（核心写操作；先校 Turnstile 再判重复签到，成功直接返回 `amount` 与最新 `balance`） |
| `GET` | `/api/checkin/status` | Header `Authorization: Bearer <jwt>` | 网页端签到状态查询（与 Mini App 共享同一状态） |
| `POST` | `/api/checkin` | Header `Authorization: Bearer <jwt>` | 网页端签到接口（同样强制校验 `verificationToken`） |
| `GET` / `POST` | `/api/captcha/generate?action=checkin` & `/api/captcha/verify` | 无需鉴权 | 仅当 `verification.checkin.type == "custom_captcha"` 时使用的图形验证码接口 |
| `POST` | `/api/telegram-miniapp/route-packages/{id}/purchase` | Header `x-telegram-init-data` | 购买线路套餐（不可撤回消费，**严禁调用**） |
| `POST` | `/api/telegram-miniapp/route-subscriptions/{id}/auto-renew` | Header `x-telegram-init-data` | 修改自动续费开关（写操作，**严禁调用**） |

---

## 4. 打码服务集成（2Captcha / NSLSolver）与签到状态机

### 4.1 2Captcha API v2 协议对齐（推荐默认，`src/autosignin/providers/twocaptcha.py`）

框架通过 `CaptchaSolver` 抽象直接复用内置异步 `httpx` 客户端调用 2Captcha API v2（避免官方同步 `2captcha-python` 阻塞事件循环）：

- **创建任务**：`POST https://api.2captcha.com/createTask`
  - 无代理默认使用 `TurnstileTaskProxyless`（遵循官方 Standalone Turnstile 规范，仅传 `websiteURL` 与 `websiteKey`，不强传旧版 `userAgent`）；
  - 若配置了 `proxy`（如 `http://user:pass@host:port` 或 `socks5://host:port`），自动切换为 `TurnstileTask` 并解析 `proxyType` / `proxyAddress` / `proxyPort` / `proxyLogin` / `proxyPassword`；
- **轮询结果**：`POST https://api.2captcha.com/getTaskResult`
  - 按官方建议每 `poll_interval`（默认 `5.0s`）轮询，直至 `status == "ready"` 提取 `solution.token` 与 `solution.userAgent`（返回 UA 时自动同步给 `/checkin` 请求保持指纹一致）；
- **错误与计费处理**：
  - `ERROR_KEY_DOES_NOT_EXIST` / `ERROR_ZERO_BALANCE` / `ERROR_IP_NOT_ALLOWED` → 立即返回 `ERROR` 不重试；
  - `ERROR_NO_SLOT_AVAILABLE`（队列满）→ 自动退避重试，耗尽后返回 `FAILED`；
  - `ERROR_CAPTCHA_UNSOLVABLE` → 返回 `FAILED`（2Captcha 官方自动退费）；
  - 余额查询：`POST https://api.2captcha.com/getBalance`。

### 4.2 NSLSolver API 兼容（`src/autosignin/providers/nslsolver.py`）

- 同步单请求 `POST https://api.nslsolver.com/solve`（Header `X-API-Key`），支持 `type="turnstile"` 与带 `proxy` 的全页 `type="challenge"`（后者按需过盾并切同代理客户端回放 `cf_clearance`）；
- 兼容保留顶层 `nslsolver:` 与 `options.nslsolver` 旧配置写法。

### 4.2 签到状态机

1. **获取 Mini App 凭证**：通过 `BotSession.request_web_app_init_data("https://mambo-hachimi.biliblili.uk/telegram-miniapp", from_bot_menu=False)` 获取 `initData`。失败返回 `ERROR`。
2. **直连查询今日签到状态**：使用桌面 Chrome UA 直连调用 `GET /api/telegram-miniapp/checkin/status`（入口与 `finally` 均清理该域名 Cookie，避免多账号串号）：
   - 若 `success == true` 且 `hasCheckedInToday == true` → 直接返回 `ALREADY_SIGNED`（**零调用 NSLSolver、零扣费**），携带 `今日已获`（`amount`）、`签到时间`（`checkInTime` 本地时间），并补查 `auth` 与 `emby-accounts`（补查失败静默降级）。
3. **可选预检站点签到开关**：直连 `GET /api/settings/site/public`（默认开启，可由 `options.check_site_config: false` 关闭）。若 `signInEnabled` 明确为 `false`，直接返回 `FAILED("站点暂未开放签到")`（不调用打码）。
4. **动态识别并完成人机验证**：直连 `GET /api/settings/verification/public` 读取 `checkin` 策略：
   - `enabled == false` 或 `type == "none"`：无需 `verificationToken`，直接进入步骤 5；
   - `type == "cloudflare_turnstile_v2"`（或 `v3`）：调用 `NSLSolverClient.solve_turnstile(site_key, url)` 获取一次性 `token`；未配置 API Key 时返回明确 `FAILED`；
   - `type == "custom_captcha"`：调用 `/api/captcha/generate?action=checkin` + 框架 `VisionRecognizer` + `/api/captcha/verify` 换取 `sessionId`；
   - 其他未支持类型 → 返回 `FAILED`。
5. **执行签到**：调用 `POST /api/telegram-miniapp/checkin`（`retry_on_status=False`，Body 为 `{"verificationToken": token}` 或 `{}`）：
   - HTTP 200 且 `success == true` 且含合法非负数字 `amount` → 判定 `SUCCESS`，优先使用响应中自带的最新 `balance`；当 `enrich_info: true` 时补查 `auth` 与 `emby-accounts` 更新会员等级与 Emby 到期时间（补查失败静默降级，绝不覆盖 `SUCCESS`）；
   - HTTP 400/非 200 且 `hasCheckedIn == true`（或文案命中“已签到”且二次核验确认）→ 返回 `ALREADY_SIGNED`；
   - 其他业务错误文案（如 `人机验证失败，请重试`）→ 返回 `FAILED`；
   - HTTP 5xx 无明确业务文案 → 返回 `ERROR`；
   - 其他无法识别结构 → 返回 `UNKNOWN`（绝不兜底假成功）。

---

## 5. 各状态真实响应样本（已脱敏，全部来自现网实测）

### 5.1 签到状态查询 `GET /api/telegram-miniapp/checkin/status`

- **今日未签到（HTTP 200）**：
  ```json
  {
    "success": true,
    "hasCheckedInToday": false,
    "amount": 0,
    "currencyUnit": "STARRY"
  }
  ```
- **今日已签到（HTTP 200）**：
  ```json
  {
    "success": true,
    "hasCheckedInToday": true,
    "amount": 4.27,
    "currencyUnit": "STARRY",
    "checkInTime": "2026-12-14T12:32:55.934Z"
  }
  ```

### 5.2 验证策略查询 `GET /api/settings/verification/public`（HTTP 200，节选）

```json
{
  "checkin": {
    "type": "cloudflare_turnstile_v2",
    "enabled": true,
    "siteKey": "0x4AAAAAAB5_0tUcL7Homqv5",
    "scoreThreshold": "0.8",
    "theme": "light",
    "size": "normal"
  }
}
```

### 5.3 站点公共配置 `GET /api/settings/site/public`（HTTP 200，节选）

```json
{
  "siteName": "結束バンド - Live House管理平台",
  "signInEnabled": "true",
  "signInMinAmount": "0.9",
  "signInMaxAmount": "5",
  "currencyUnit": "STARRY"
}
```

### 5.4 用户信息查询 `POST /api/telegram-miniapp/auth`（HTTP 200，已脱敏）

```json
{
  "success": true,
  "user": {
    "id": 3059,
    "userName": "***",
    "nickName": null,
    "email": "***",
    "rCoin": 257.2,
    "authority": 1,
    "telegramId": "***",
    "level": 1,
    "exp": 180,
    "membership": {
      "level": 1,
      "exp": 180,
      "name": "会员",
      "privileges": {
        "featureCheckIn": true
      }
    }
  },
  "token": "***"
}
```

### 5.5 Emby 账号状态查询 `POST /api/telegram-miniapp/emby-accounts`（HTTP 200，已脱敏）

```json
{
  "success": true,
  "accounts": [
    {
      "id": "***",
      "name": "PiliPili X 結束バンド",
      "url": "***",
      "isActive": true,
      "activateTo": "2027-01-08T16:06:21.960Z",
      "embyId": "***",
      "status": "normal"
    }
  ]
}
```

### 5.6 首次签到成功 `POST /api/telegram-miniapp/checkin`（HTTP 200）

```json
{
  "success": true,
  "message": "签到成功",
  "amount": 4.27,
  "currencyUnit": "STARRY",
  "balance": 257.2,
  "hasCheckedIn": true
}
```

### 5.7 重复签到 `POST /api/telegram-miniapp/checkin`（HTTP 400）

- **带有效 `verificationToken` 重复提交**：
  ```json
  {
    "success": false,
    "message": "今日已签到，请明天再来",
    "hasCheckedIn": true,
    "amount": 4.27,
    "currencyUnit": "STARRY",
    "balance": 257.2
  }
  ```
- **未带或无效 `verificationToken`**：
  ```json
  {
    "success": false,
    "message": "人机验证失败，请重试"
  }
  ```

---

## 6. 通知字段映射与配置项说明

| `CheckinResult` 字段 | 数据来源 | 备注 |
|---|---|---|
| `status` | `/api/telegram-miniapp/checkin/status`、`/api/settings/site/public`、`/api/settings/verification/public` 与 `/api/telegram-miniapp/checkin` | 精确区分 `SUCCESS` / `ALREADY_SIGNED` / `FAILED` / `ERROR` / `TIMEOUT` / `UNKNOWN` |
| `points_earned` | `POST /api/telegram-miniapp/checkin` 的 `amount` | 保留两位小数（如 `4.27`） |
| `total_points` | 签到成功优先取响应中的 `balance`（或补查 `/auth` 的 `user.rCoin`）；已签到取补查 `/auth` 的 `user.rCoin` | 保留两位小数（如 `257.2`） |
| `points_unit` | 优先使用接口返回的 `currencyUnit`（默认 `"STARRY"`） | 与现网一致 |
| `extra_info["今日已获"]` | 已签到时取 `checkin/status` 或重复签到响应的 `amount` | 仅当 `amount > 0` 时展示 |
| `extra_info["签到时间"]` | 已签到时取 `checkin/status` 的 `checkInTime`（UTC 转本地 `YYYY-MM-DD HH:MM`） | 仅在字段存在时展示 |
| `extra_info["会员等级"]` | `POST /api/telegram-miniapp/auth` 的 `user.membership.name` + `Lv.<level>`（如 `会员 (Lv.1)`） | `options.enrich_info: true`（默认开启）时附加 |
| `extra_info["到期"]` | `POST /api/telegram-miniapp/emby-accounts` 的 `accounts[0].activateTo`（UTC 转本地 `YYYY-MM-DD HH:MM`） | 已过期展示 `已过期` |
| `extra_info["Emby"]` | 当账号未激活或 `status != "normal"` 时填入具体异常状态 | 正常激活时不赘述 |

- **隐私保护**：绝不将 `telegramId`、`userName`、`email`、`token`、`X-API-Key`、`api_key`、`embyId`、`url`、`userConnectionUrls`、`X-Telegram-Init-Data` 写入 `extra_info`、推送卡片或日志。
- **配置项说明**：
  - **推荐全局配置**（顶层 `captcha:`，所有账号/服务共享）：
    ```yaml
    captcha:
      provider: "2captcha"          # 可选: 2captcha（推荐）| nslsolver
      api_key: "your-2captcha-api-key"
      # base_url: ""                # 留空自动使用官方默认地址
      # timeout: 120
      # poll_interval: 5.0          # 2captcha 轮询间隔（秒）
      # max_retries: 2
      # proxy: ""                   # 可选：http://user:pass@host:port 或 socks5://host:port
    ```
  - **单服务局部覆盖（`options`）**：
    - `web_app_url` / `api_base`：覆盖默认 Mini App 与 API 基址；
    - `check_site_config`：默认 `true`，签前预查 `signInEnabled`；
    - `enrich_info`：默认 `true`，补查余额、会员等级与 Emby 到期时间（补查失败静默降级，不覆盖成功状态）；
    - `captcha`：可选，支持直接填 API Key 字符串或字典（`provider` / `api_key` / `base_url` / `timeout` / `poll_interval` / `max_retries` / `proxy`）覆盖全局配置（仍兼容旧版 `options.nslsolver`）。
