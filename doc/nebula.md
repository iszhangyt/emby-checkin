# Nebula Emby 签到服务文档（新版重构）

## 1. 基本信息

| 项目 | 值 |
|---|---|
| 服务名称 | Nebula Emby（星云 / Nebula Media） |
| 处理器注册名 (`handler`) | `nebula` |
| 机器人用户名 | `@Nebula_Account_bot` |
| 机器人简介 | `账号、续期、签到和客服`（完整描述：`账号、续期、签到、设备和服务器地址都在这里。直接发文字就能联系客服。`） |
| Mini App / API 基址 | `https://emby.nebula-media.org/tg`（REST API 基址 `https://emby.nebula-media.org`，接口前缀 `/api/v1`） |
| 所属交互模式 | Telegram Mini App 认证换 Token + 动作挑战人机验证（`MiniAppApiFlow` + `CaptchaSolver`） |
| 人机验证机制 | 当 `membership.checkin.guarded == true` 时通过 `POST /api/v1/actions` 动态下发；当前现网实测返回 `provider: "hcaptcha"`（前端同时兼容 `turnstile` 与 `hcaptcha`，也可能下发 `challenge: null` 无验证） |
| 打码服务说明 | 复用框架统一 `CaptchaSolver` 抽象（已预留 `solve_hcaptcha()` 与 `solve_turnstile()`）。**实测确认**：`2captcha` 官方已下线 hCaptcha Token API（`/api-docs/hcaptcha` 404，提交 `HCaptchaTaskProxyless` 返回 HTTP 500），`nslsolver` 亦不支持 hCaptcha；当前两者均仅可用于服务端下发 `turnstile` 时，若服务端下发 `hcaptcha` 需后续接入支持 hCaptcha 的打码商 |
| 是否需要 AI | 否 |
| 积分单位 | `积分`（新版已由旧版“牛币”统一改为“积分”，可用积分 = `max(0, balance - reserved)`） |
| 签到奖励区间 | `1 ~ 10 积分`（由 `checkin.award_min` / `checkin.award_max` 下发） |
| 探测与更新日期 | 2026-12-26（已现场实测 Bot 资料、`/start` 新版面板、`RequestWebView` 静默换取 `initData`、`POST /api/v1/telegram/app/session`、`GET /api/v1/points/checkin`、`GET /api/v1/account/membership`、`GET /api/v1/points`、`GET /api/v1/site` 与 `POST /api/v1/actions` 挑战下发；因 `POST /api/v1/actions/<id>` 受 hCaptcha 门控，最终签到提交与重复提交响应按前端源码精确对齐，标注 `【待下次实测确认】`） |

---

## 2. 官方命令与功能说明

通过 `users.GetFullUser` 读取到的官方注册命令、Bot 菜单按钮与历史/实测效果如下：

| 入口 / 命令 | 官方描述 | 实测响应方式与效果 | 安全等级 |
|---|---|---|---|
| 官方注册命令列表 | 无（`commands: []`） | 新版机器人已清空斜杠命令注册表；**直接发送普通文本消息会被转发给客服**，请勿向机器人发送无关文字 | ⚠️ 严禁发送无关文本 |
| `/start` | 未在命令表注册（仍可用） | 返回带图片欢迎卡片，显示账号有效期、当前积分与连续签到天数，并附带 `签到` 与 `打开` 两个 `web_app` 内联按钮（来源：2026-12-26 历史消息） | ✅ 安全只读 |
| Bot Menu Button | `面板`（`BotMenuButton`） | 打开新版 Mini App `https://emby.nebula-media.org/tg`，可通过 `messages.RequestWebView(..., from_bot_menu=True)` 静默获取 `tgWebAppData`（`initData`） | ✅ **签到核心入口（不产生聊天未读）** |

> **关键行为特征**：
> 1. 新版彻底迁移了站点域名与整套 API：由旧版 `https://web.nebula-media.org` + `X-InitData` + `/api/v1/tg/*` 全面重构为 `https://emby.nebula-media.org/tg` + `POST /api/v1/telegram/app/session` 换取 `X-Emby-Token`；
> 2. `POST /api/v1/telegram/app/session` 单次响应即携带 `token`、`user`、`site` 与完整的 `home` 聚合快照（含 `checkin`、`points`、`membership`、`playback`），今日已签到或签到关闭时**无需额外请求，且零打码消耗**；
> 3. 机器人侧仅作入口与客服通道，签到全程静默通过 Mini App API 完成，处理器保持 `mark_read_on_finish = False`。

---

## 3. 面板结构、按钮与 API 地图

### 3.1 `/start` 主面板（来源：2026-12-26 历史消息，已脱敏）

- **消息类型**：带图片消息（`MessageMediaType.PHOTO`）
- **文本结构**：
  ```text
  有效期到 2027年12月15日
  积分 440 · 连续签到 0 天
  ```
- **内联按钮清单**：

| 行/列 | 按钮文案 | 类型 | 目标 URL | 备注 |
|---|---|---|---|---|
| 0, 0 | `签到` | `web_app` | `https://emby.nebula-media.org/tg?go=checkin` | 打开 Mini App 并自动触发签到动作 |
| 0, 1 | `打开` | `web_app` | `https://emby.nebula-media.org/tg` | 打开 Mini App 首页 |

### 3.2 新版 Mini App 核心 API 地图（`https://emby.nebula-media.org`）

| 方法 | 路径 | 鉴权方式 | 用途与安全级别 |
|---|---|---|---|
| `POST` | `/api/v1/telegram/app/session` | Body `{"init_data": "<tgWebAppData>"}` | 用 Telegram Mini App `initData` 换取会话 `token` 与 `home` 全量首页快照（✅ 安全只读） |
| `GET` | `/api/v1/points/checkin` | Header `X-Emby-Token` | 查询今日签到状态、开关、连续天数、下次可签时间与奖励区间（✅ 安全只读） |
| `GET` | `/api/v1/points` | Header `X-Emby-Token` | 查询当前积分余额与冻结积分 `{balance, reserved}`（✅ 安全只读） |
| `GET` | `/api/v1/account/membership` | Header `X-Emby-Token` | 查询会员类型、到期时间、保号状态及 `checkin.guarded` 标志（✅ 安全只读） |
| `GET` | `/api/v1/site` | 无需鉴权 | 获取站点品牌与基础信息（✅ 安全只读） |
| `POST` | `/api/v1/points/checkin` | Header `X-Emby-Token` | **非受控模式（`guarded=false`）直签接口**（核心写操作；若服务端要求验证则返回 `code: "action_required"`） |
| `POST` | `/api/v1/actions` | Header `X-Emby-Token`，Body `{"action": "checkin", "ref": ""}` | **受控模式（`guarded=true`）申请动作会话**，返回一次性提交 `path`、`wait_ms` 与 `challenge` 配置 |
| `POST` | `/api/v1/actions/{id}` | Header `X-Emby-Token`，Body `{"challenge": "<token或空串>"}` | **提交受控签到动作**（核心写操作，需等待 `wait_ms` 后提交） |
| `POST` | `/api/v1/points/offers/{id}/redeem` | Header `X-Emby-Token` + `Idempotency-Key` | ⛔ 积分兑换续期/套餐（不可撤回消费，**严禁调用**） |
| `POST` | `/api/v1/redeem` | Header `X-Emby-Token` | ⛔ 使用兑换码（写操作，**严禁调用**） |
| `POST` | `/api/v1/account/keepalive/restore` | Header `X-Emby-Token` | ⛔ 恢复保号停用账号（写操作，**严禁调用**） |
| `POST` | `/api/v1/pro/me/plan/renew` / `/api/v1/pro/me/packs` | Header `X-Emby-Token` | ⛔ 套餐/流量包购买与续费（不可撤回消费，**严禁调用**） |
| `POST` | `/api/v1/telegram/app/link` / `/register` / `/password` | Body `init_data` | ⛔ 账号绑定/注册/改密（写操作，**严禁调用**） |

---

## 4. 签到流程与状态机

### 4.1 签到状态机

1. **获取 Mini App 凭证**：调用 `BotSession.request_web_app_init_data("https://emby.nebula-media.org/tg", from_bot_menu=True)` 静默获取 `initData`。获取失败返回 `ERROR`。
2. **建立会话并读取首页快照**：调用 `POST /api/v1/telegram/app/session`（Body `{"init_data": init_data}`，不携带 `Cookie`）：
   - HTTP 429 → `FAILED`（频率限制）；
   - 错误码 `init_data_invalid` → `FAILED`（Telegram 授权数据失效）；
   - 错误码 `not_on_this_site` 或 `linked == true` 但无 `token` 且含 `site_id` → `FAILED`（账号归属其他站点）；
   - `linked == false` → `FAILED`（Telegram 尚未绑定 Nebula 账号）；
   - 成功获取 `token` 后，从 `home` 提取 `checkin`、`points`、`membership`、`playback`；若 `home` 未携带某子对象，按需使用 `X-Emby-Token` 补查 `GET /api/v1/points/checkin`、`GET /api/v1/points`、`GET /api/v1/account/membership`。
3. **预检今日签到状态与开关（零打码消耗）**：
   - `checkin.checked_in_today is True` → 直接返回 `ALREADY_SIGNED`，携带当前可用积分、`连续签到`、`下次签到` 与账号到期/保号信息；
   - `checkin.enabled is False` → 直接返回 `FAILED("站点暂未开放签到")`。
4. **执行签到（自动兼容受控与直签双模式）**：
   - **当 `membership.checkin.guarded is not True`**：先直接调用 `POST /api/v1/points/checkin`（禁用状态码自动重试）；若返回错误码 `action_required`，自动转入下方受控动作流程；
   - **当 `membership.checkin.guarded is True`（当前现网默认模式）**：
     1. 调用 `POST /api/v1/actions`，Body 为 `{"action": "checkin", "ref": ""}`（遇 HTTP 503 时遵照 `Retry-After` 短退避重试）；校验返回 `path` 严格匹配 `^/api/v1/actions/[\w-]{1,64}$`；
     2. 计算服务端要求的最小等待时长 `wait_ms = min(10000, max(0, wait_ms))`；
     3. 根据 `challenge` 并发执行人机验证求解与 `wait_ms` 等待：
        - `challenge is None`：无需打码，等待 `wait_ms` 后提交空字符串 `""`；
        - `challenge.provider == "turnstile"`：调用 `CaptchaSolver.solve_turnstile(site_key, url, action=challenge.action, cdata=challenge.cdata)`；
        - `challenge.provider == "hcaptcha"`：调用 `CaptchaSolver.solve_hcaptcha(site_key, url)`；
        - 未配置打码服务或当前打码商不支持对应验证类型时，返回明确 `FAILED` / `ERROR` 提示；
     4. 调用 `POST <path>`（Body `{"challenge": token}`，禁用状态码自动重试）：
        - 若返回错误码 `challenge_failed` 且剩余验证重试次数 > 0，可重新向 `/api/v1/actions` 申请一次新会话重试（默认最多重试 1 次，可通过 `options.max_challenge_retries` 调整，防止无限扣费）。
5. **结果判定与容错核验**：
   - HTTP 200 且响应包含合法非负整数 `awarded` → 判定 `SUCCESS`，提取 `points_earned = awarded`、`total_points = balance`（若响应缺 `balance` 则容错补查 `GET /api/v1/points`）、`streak`、`next_at`；
   - 错误码 `already_checked_in`（或非 200 后二次查询 `GET /api/v1/points/checkin` 确认 `checked_in_today is True`）→ 判定 `ALREADY_SIGNED`（并尽力刷新 `GET /api/v1/points` 补全余额，失败静默降级）；
   - 命中明确业务错误码（`checkin_disabled`、`challenge_failed`、`points_withheld`、`too_many_attempts`、`too_many_requests`、`not_found`、`try_again`、`session_required`、`telegram_used` 等）→ 判定 `FAILED` 并附带友好中文原因；
   - HTTP 5xx 且无明确业务错误 → 判定 `ERROR`；
   - 其他无法识别结构 → 判定 `UNKNOWN`（绝不兜底假成功）。

---

## 5. 各状态真实响应样本（已脱敏）

### 5.1 会话建立与首页快照 `POST /api/v1/telegram/app/session`（来源：2026-12-26 现场实测，已脱敏节选）

```json
{
  "linked": true,
  "token": "***",
  "expires_at": "2026-12-26T17:21:29.897763Z",
  "site": {
    "id": "***",
    "name": "***",
    "tier": "free"
  },
  "user": {
    "id": "***",
    "name": "***",
    "has_password": true
  },
  "home": {
    "checkin": {
      "enabled": true,
      "checked_in_today": false,
      "streak": 0,
      "next_at": "2026-12-26T05:21:29Z",
      "award_min": 1,
      "award_max": 10
    },
    "points": {
      "balance": 440,
      "reserved": 0
    },
    "membership": {
      "checkin": {
        "guarded": true
      },
      "kind": "free",
      "tier": "free",
      "expires_at": "2027-12-15T13:04:36Z",
      "keepalive": {
        "applies": false,
        "min_watch_seconds": 0,
        "deadline": null,
        "state": "ok",
        "can_restore": false
      },
      "renew_with": ["purchase", "code", "points"]
    },
    "playback": {
      "can_play": true,
      "code": "ok",
      "blocks": ""
    }
  }
}
```

### 5.2 签到状态查询 `GET /api/v1/points/checkin`（来源：2026-12-26 现场实测）

```json
{
  "enabled": true,
  "checked_in_today": false,
  "streak": 0,
  "next_at": "2026-12-26T05:21:29Z",
  "award_min": 1,
  "award_max": 10
}
```

### 5.3 积分余额查询 `GET /api/v1/points`（来源：2026-12-26 现场实测）

```json
{
  "balance": 440,
  "reserved": 0
}
```

### 5.4 动作挑战申请 `POST /api/v1/actions`（来源：2026-12-26 现场实测）

```json
{
  "challenge": {
    "action": "checkin",
    "cdata": "nt-***",
    "provider": "hcaptcha",
    "site_key": "c620e7ca-bf6a-4352-a918-b36c09426bb2"
  },
  "expires_at": "2026-12-26T05:23:47.651Z",
  "not_before": "2026-12-26T05:21:50.38Z",
  "path": "/api/v1/actions/***",
  "wait_ms": 3198
}
```

### 5.5 首次签到成功响应 `POST /api/v1/actions/{id}` 或 `POST /api/v1/points/checkin`（来源：新版前端源码解析，`【待下次实测确认】`）

```json
{
  "awarded": 5,
  "balance": 445,
  "streak": 1,
  "next_at": "2026-12-27T00:00:00Z"
}
```

### 5.6 常见错误响应结构（来源：新版前端错误解析器 `Bt` 与错误码表 `rr`/`bt`，`【待下次实测确认】`）

- 非 2xx JSON 统一包含 `code`/`Code` 与 `error`/`Error`（并可能附带 `Retry-After` 响应头）：
  ```json
  {
    "code": "already_checked_in",
    "error": "already checked in"
  }
  ```
- 已确认的签到相关错误码：
  - `already_checked_in` → 今天已签到（转判 `ALREADY_SIGNED`）
  - `checkin_disabled` → 签到没有开放
  - `action_required` → 直签接口要求走 `/api/v1/actions` 动作挑战
  - `challenge_failed` → 验证没有通过，再试一次
  - `not_found` → 动作会话已过期（等得太久）
  - `try_again` → 服务端繁忙，过一会儿再试
  - `points_withheld` → 积分正在核对，问一下客服
  - `too_many_attempts` / `too_many_requests` → 操作太频繁了（HTTP 429）
  - `init_data_invalid` → Telegram Mini App 认证数据失效
  - `not_on_this_site` → 账号归属其他站点

---

## 6. 通知字段映射与配置项说明

| `CheckinResult` 字段 | 数据来源 | 备注 |
|---|---|---|
| `status` | `/api/v1/telegram/app/session`、`/api/v1/points/checkin`、`/api/v1/actions` 与提交响应 | 精确区分 `SUCCESS` / `ALREADY_SIGNED` / `FAILED` / `ERROR` / `TIMEOUT` / `UNKNOWN` |
| `points_earned` | 签到成功响应的 `awarded` | 仅首次签到成功时有值 |
| `total_points` | 签到成功取响应中的 `balance`（缺失时容错补查 `GET /api/v1/points`）；已签到取 `max(0, points.balance - points.reserved)` | 展示当前最新可用积分 |
| `points_unit` | 固定 `"积分"` | 与新版机器人 `/start` 和 Mini App 文案一致 |
| `extra_info["连续签到"]` | `streak`（`> 0` 时展示，如 `3 天`） | 首次或连续天数大于 0 时附带 |
| `extra_info["下次签到"]` | `next_at`（UTC ISO 8601 转本地时区 `YYYY-MM-DD HH:MM`） | 签到成功或今日已签到时展示 |
| `extra_info["到期"]` | `membership.expires_at`（`kind == "whitelist"` 且无到期时间显示 `永久有效`，过期显示 `已过期`，正常显示本地 `YYYY-MM-DD HH:MM`） | `options.enrich_info: true`（默认开启）时展示 |
| `extra_info["保号"]` | 当 `keepalive.applies == true` 且 `keepalive.state != "ok"`（`warning` / `suspended`）时展示告警与截止时间 | 正常或不适用时不赘述 |
| `extra_info["状态"]` | 当 `playback.can_play == false` 时展示播放受限提示（如 `播放受限`） | 正常时不赘述 |
| `message` | 精炼中文摘要（如 `签到成功 (+5 积分)` 或 `今日已签到，下次签到时间: 2026-12-27 08:00`） | 保留给日志与控制台排查 |

- **隐私保护**：绝不将 `token`、`init_data`、`user.id`、`user.name`、`devices`、`last_ip`、`addresses`、`viewings`、`cdata` 等敏感信息写入 `extra_info`、推送卡片或日志摘要。
- **配置项说明**：
  - **推荐全局配置**（顶层 `captcha:`，与 `bocchi` 等服务共享）：
    ```yaml
    captcha:
      provider: "2captcha"          # 当前内置 2captcha / nslsolver 均不支持 hCaptcha（仅支持 Turnstile）；若站点下发 hCaptcha 需接入支持 hCaptcha 的打码商
      api_key: "your-api-key"
    ```
  - **单服务局部覆盖（`options`）**：
    - `web_app_url` / `api_base`：可选覆盖默认 Mini App 与 API 基址（默认 `https://emby.nebula-media.org/tg`）；
    - `enrich_info`：默认 `true`，在通知中附带账号到期、保号预警与播放状态；
    - `max_challenge_retries`：受控挑战返回 `challenge_failed` 时的最大重试次数（默认 `1`，设为 `0` 不重试）；
    - `captcha`：可选，局部覆盖顶层 `captcha` 配置（支持字符串 API Key 或字典配置）。
