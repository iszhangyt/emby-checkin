# 纸片人 Emby 签到服务文档

## 1. 基本信息

| 项目 | 值 |
|---|---|
| 服务名称 | 纸片人 Emby（纸片人传送门） |
| 处理器注册名 (`handler`) | `zpr` |
| 机器人用户名 | `@zpr_emby_bot` |
| 机器人简介 | `🚪 纸片人传送门 从这里进入纸片人的世界` |
| 网页控制台基址 | `https://zpr-emby-bot.9521732.xyz`（REST API 前缀 `/api/v1`） |
| 所属交互模式 | Web API 签到型（优先 `/checkin` 按钮一次性 `token` 登录以贴合手动流程，失败自动降级 Mini App `tgWebAppData` 登录） |
| 是否需要 AI | 否（无图形验证码、无 Turnstile/人机挑战） |
| 积分单位 | `纸币`（昵称 `软纸币`），另有保号核心指标 `活力值`（上限 `14 AP`） |
| 探测日期 | 2026-12-13（2026-12-14 补测有 Emby 账号首次签到） |

---

## 2. 官方命令与功能说明

通过 `users.GetFullUser` 读取到的官方注册命令及实测效果如下：

| 命令 | 官方描述 | 实测响应方式与效果 | 安全等级 |
|---|---|---|---|
| `/start` | `绑定账号、免密登录或查看个人概况` | 机器人回复带新版媒体特性的消息（在 Pyrogram 2.0.106 旧 TL Layer 下表现为 `MessageMediaUnsupported` 且文本为空），并自动清理用户发出的 `/start` | ⚠️ 旧版 Pyrogram 不可读正文 |
| `/login` | `获取 Web 一键免密登录凭证` | 回复纯文本 + URL 按钮 `🚀 一键免密登录 Web 控制面板`，URL 为 `https://zpr-emby-bot.9521732.xyz/bind?token=***&redirect=%2Fdashboard`（5 分钟有效、单次使用） | ✅ 安全（备选登录入口） |
| `/checkin` | `每日签到领纸币与活力值` | 回复纯文本提醒 + URL 按钮 `🎁 立即前往网页签到`，URL 格式与 `/login` 相同（`/bind?token=***&redirect=%2Fdashboard`）；机器人会定时自动清理历史回复 | ✅ 安全（Web 主登录入口） |
| `/wallet` | `查询纸币余额、活力值与观影资格` | 回复纯文本个人资产卡片（含纸币余额、活力值、观影资格、背包道具）；过一段时间后会被自动清理 | ✅ 安全（只读） |
| `/bag` | `查看背包中的抽奖券与补签卡` | 回复纯文本背包道具列表或空背包提示 | ✅ 安全（只读） |
| `/route` | `查看 Emby 线路信息` | 无 Emby 账号时提示 `⚠️ 仅拥有正常 Emby 账号的用户可查看线路信息。` | ✅ 安全（只读） |
| `/help` | `查看指令说明与帮助中心` | 回复完整指令帮助指南 + URL 按钮 `📊 进入世界控制台`（同样携带一次性 `token`） | ✅ 安全（只读） |
| `/id` | `查询用户与当前群组 ID` | 回复用户 Telegram ID 与群组配置提示 | ✅ 安全（只读） |
| `/lotteries` | `查看进行中的抽奖活动` | 只读查询抽奖活动 | ✅ 安全（只读） |
| `/transfer` | `查看群内快捷转账指引` | 只读指引 | ✅ 安全（只读） |
| `/roll` | `参与纸片人赌场抽奖（/roll [1-5]）` | 涉及纸币消费抽奖，**未触发** | ⛔ 禁止自动调用 |

> **关键行为特征**：
> 1. 机器人本身**不直接完成签到**，`/checkin` 仅返回携带一次性绑定令牌的网页链接，真实签到由前端 SPA 调用后端 REST API `POST /api/v1/economy/check-in` 完成；
> 2. 机器人对历史 `/checkin`、`/wallet` 等回复消息会定时自动清理，且签到成功后**不会**主动在 Telegram 私聊中推送通知；
> 3. 后端同时原生支持 **Telegram Mini App 静默登录**（`POST /api/v1/auth/telegram-tma-login`）与 **一次性链接令牌登录**（`POST /api/v1/auth/telegram-bind`），两种方式均签发标准 Bearer JWT（有效期约 6 小时）。

---

## 3. 面板结构与按钮地图

### 3.1 `/checkin` 回复消息（脱敏）

```text
🎁 今日签到提醒

做任务、看番、签到，都能攒一点软纸币！
为了保障数据安全与防刷机制，每日签到仅限在网页控制面板进行。

👇 请点击下方按钮直达：
```

| 行/列 | 按钮文案 | 类型 | 目标 URL（脱敏） | 备注 |
|---|---|---|---|---|
| 0, 0 | `🎁 立即前往网页签到` | `url` | `https://zpr-emby-bot.9521732.xyz/bind?token=***&redirect=%2Fdashboard` | 提取 query 参数 `token` 即可换取 JWT |

### 3.2 `/wallet` 资产卡片对比（脱敏）

- **无 Emby 账号实测样本**：
  ```text
  💳 纸片人 · 个人资产卡片

  👤 *** [👤 普通居民]
  • 纸币余额： 20 纸币
  • 活力值： 14 / 14 AP
  • 观影资格： ⚪ 未开通
  • 背包道具： 暂无待用道具
  ```
- **有 Emby 账号实测样本**：
  ```text
  💳 纸片人 · 个人资产卡片

  👤 *** [👤 普通居民]
  • 纸币余额： 599 纸币
  • 活力值： 13 / 14 AP
  • 观影资格： ✅ 正常活跃 (***)
  • 背包道具： 📅 补签卡 ×6
  ```

### 3.3 网页端核心 API 地图（`https://zpr-emby-bot.9521732.xyz/api/v1`）

| 方法 | 路径 | 鉴权 | 用途与安全级别 |
|---|---|---|---|
| `POST` | `/auth/telegram-bind` | 无（Body: `{"token": "***"}`） | 一次性链接令牌换取 JWT（主认证方式，与手动流程一致） |
| `POST` | `/auth/telegram-tma-login` | 无（Body: `{"init_data": "***"}`） | Mini App 静默登录换取 JWT（降级/可选认证方式） |
| `GET` | `/economy/check-in/status` | `Bearer <JWT>` | 查询今日是否已签到、今日奖励与日期（只读） |
| `POST` | `/economy/check-in` | `Bearer <JWT>` | **执行每日签到**（核心写操作） |
| `GET` | `/wallets/me` | `Bearer <JWT>` | 查询当前 `paper_balance`（纸币）与 `ap_balance`（活力值）（只读） |
| `GET` | `/economy/check-in/streak-status` | `Bearer <JWT>` | 查询当前连续签到天数 `streak_days` 与里程碑状态（只读） |
| `GET` | `/emby/me` | `Bearer <JWT>` | 查询 Emby 绑定状态、活跃/封存/封禁状态（只读） |
| `GET` | `/economy/branding` | 可选 | 获取站点品牌配置（`ap_max=14`、`currency_name="纸币"` 等）（只读） |
| `POST` | `/casino/roll`、`/wallets/transfer`、`/economy/check-in/use-makeup-card`、`/emby/password-reset` | `Bearer <JWT>` | ⛔ 消费/写操作接口，**严禁调用** |

---

## 4. 签到流程与状态机

### 4.1 保号与活力值机制（经双账号实测确认）

- **有 Emby 账号**：每日 `00:05` 左右服务端执行 `DAILY_DECAY` 自动扣除 `-1 AP`（上限 `14 AP`），每日签到补回 `+1 AP` 实现保号；若活力值归零（`ap_balance <= 0` 或 Emby 状态进入 `DORMANT`），播放服务暂停，需用纸币续命。
- **无 Emby 账号**：`ap_balance` 不触发每日衰减（长期保持 `14 / 14`），因此签到时 `ap_granted` 为 `0`；此外，部分日期或无 Emby 账号的每日纸币奖励 `paper_reward` 可能为 `0`（历史实测正常区间为 `1~10` 纸币，且连签达到 `3/7/15/30/60/100/233/1000` 天可获里程碑奖励）。

### 4.2 双认证通道 + API 签到状态机

1. **获取 JWT 令牌**（支持 `options.auth_mode`: `"auto"` / `"bind"` / `"tma"`，默认 `"auto"`）：
   - **主通道（`/checkin` 链接令牌，与手动网页签到完全一致）**：向 `@zpr_emby_bot` 发送 `/checkin`，解析回复按钮 URL 中的一次性 `token` 参数，携带真实浏览器请求头（`Origin` / `Referer` / `User-Agent`）请求 `POST /api/v1/auth/telegram-bind` 换取 JWT，并在结束时标记已读。
   - **降级通道（TMA 静默登录）**：当 `/checkin` 超时或未能提取链接令牌（或显式配置 `auth_mode: "tma"`）时，通过 `BotSession.request_web_app_init_data("https://zpr-emby-bot.9521732.xyz/dashboard", from_bot_menu=True)` 获取 `tgWebAppData`，请求 `POST /api/v1/auth/telegram-tma-login` 换取 JWT；若希望严格只用 `/checkin` 绝不触发 `RequestWebView`，可配置 `options.auth_mode: "bind"`。
2. **预查今日签到状态**：调用 `GET /api/v1/economy/check-in/status`：
   - 若 `checked_in == True` → 判定 `ALREADY_SIGNED`，继续执行只读状态补全；
   - 若 `checked_in == False` → 进入下一步执行签到；
   - 若接口返回明确业务失败码（如 `WEB_NOT_ACTIVATED`、`USER_BANNED`、`USER_FROZEN`、`AUTH_FORBIDDEN`）→ 返回 `FAILED` 并附带对应中文原因；
   - 若返回不可识别结构 → 返回 `UNKNOWN`（拒绝假成功）。
3. **执行签到**：调用 `POST /api/v1/economy/check-in`（`retry_on_status=False`，避免重复提交）：
   - **HTTP 200 且包含 `paper_balance` / `paper_reward` 字段** → 判定 `SUCCESS`，提取 `paper_reward`（`points_earned`）、`paper_balance`（`total_points`）、`ap_balance`、`ap_granted`、`streak_days`、`streak_rewards`；
   - **HTTP 400 且 `error.code == "ALREADY_CHECKED_IN"`** → 判定 `ALREADY_SIGNED`；
   - **其他业务错误码**（如 `WEB_NOT_ACTIVATED`、`USER_BANNED`、`USER_FROZEN`、`RATE_LIMIT_EXCEEDED`）→ 判定 `FAILED` 并映射中文错误原因；
   - **未预期响应结构或未知状态码** → 判定 `UNKNOWN` / `ERROR`。
4. **签到后只读信息补全（`post_checkin_enrich` 风格，容错降级）**：
   - 在已持有有效 JWT 的情况下，低成本只读查询 `GET /wallets/me`（已签到分支补全 `paper_balance` 与 `ap_balance`）、`GET /economy/check-in/streak-status`（补全 `streak_days`）与 `GET /emby/me`（检查 Emby 开通与健康状态）；
   - 任何只读补查接口异常或超时均**静默降级**，绝不覆盖主签到成功状态。

---

## 5. 各状态真实响应样本（已脱敏）

### 5.1 认证成功响应（2026-12-13 实测）

- `POST /api/v1/auth/telegram-tma-login`（HTTP 200）：
  ```json
  {
    "is_new_user": false,
    "token": "***",
    "user_id": "***",
    "username": "***"
  }
  ```
- `POST /api/v1/auth/telegram-bind`（HTTP 200）：
  ```json
  {
    "token": "***",
    "user_id": "***"
  }
  ```

### 5.2 签到状态查询 `GET /api/v1/economy/check-in/status`（2026-12-13 双账号实测）

- **未签到样本（无 Emby 账号实测）**：
  ```json
  {
    "action_date": "2026-12-13",
    "ap_reward": 1,
    "checked_in": false,
    "paper_max": 10,
    "paper_min": 1,
    "today_ap_reward": null,
    "today_reward": null
  }
  ```
- **已签到样本（有 Emby 账号实测）**：
  ```json
  {
    "action_date": "2026-12-13",
    "ap_reward": 1,
    "checked_in": true,
    "paper_max": 10,
    "paper_min": 1,
    "today_ap_reward": 1,
    "today_reward": null
  }
  ```

### 5.3 首次签到成功 `POST /api/v1/economy/check-in`（2026-12-13 / 2026-12-14 双账号实测）

- **有 Emby 账号首次签到实测样本（2026-12-14，`ap_balance` 由 `12` 补回至 `13`，连签由 `66` 增至 `67`）**：
  ```json
  {
    "ap_balance": 13,
    "ap_granted": 1,
    "ap_reason": null,
    "ap_reward": 1,
    "paper_balance": 599,
    "paper_reward": 0,
    "streak_days": 67,
    "streak_rewards": [],
    "transaction_id": null
  }
  ```
- **无 Emby 账号首次签到实测样本（2026-12-13，`ap_balance` 满额 `14/14` 故 `ap_granted=0`）**：
  ```json
  {
    "ap_balance": 14,
    "ap_granted": 0,
    "ap_reason": null,
    "ap_reward": 0,
    "paper_balance": 20,
    "paper_reward": 0,
    "streak_days": 1,
    "streak_rewards": [],
    "transaction_id": null
  }
  ```

> **字段说明**：当满足纸币发放条件时，`paper_reward` 为正整数（历史实测区间 `1~10`）、`transaction_id` 非空；若遇特殊状态，`ap_reason` 可能为 `"WEB_NOT_ACTIVATED"` 或 `"AP_PAUSED_ARCHIVED"`；达成连签里程碑时 `streak_rewards` 为非空列表。

### 5.4 今日已签到 `POST /api/v1/economy/check-in`（2026-12-13 实测，HTTP 400）

```json
{
  "error": {
    "code": "ALREADY_CHECKED_IN",
    "message": "Already checked in today"
  }
}
```

### 5.5 常见业务错误码（来源：前端官方错误码映射表）

| `error.code` | 中文说明 | 判定状态 |
|---|---|---|
| `ALREADY_CHECKED_IN` | 今日已完成打卡，请明天再来 | `ALREADY_SIGNED` |
| `WEB_NOT_ACTIVATED` | Web 访问尚未激活，请先前往激活中心确认群组状态 | `FAILED` |
| `USER_BANNED` | 该用户账号已被封禁 | `FAILED` |
| `USER_FROZEN` | 该用户账号已被管理员冻结 | `FAILED` |
| `AUTH_FORBIDDEN` | 无权访问此功能 | `FAILED` |
| `AUTH_REQUIRED` / `AUTH_INVALID_TOKEN` | 登录已失效，请重新登录 | `FAILED` |
| `RATE_LIMIT_EXCEEDED` | 操作过于频繁，请稍后再试 | `FAILED` |
| `SYSTEM_ERROR` | 系统异常，请稍后重试 | `FAILED` |

### 5.6 钱包、连签与 Emby 只读响应样本（2026-12-13 双账号实测，已脱敏）

- `GET /api/v1/wallets/me`（有 Emby 账号）：
  ```json
  {
    "account_id": "***",
    "ap_balance": 13,
    "paper_balance": 599,
    "user_id": "***"
  }
  ```
- `GET /api/v1/economy/check-in/streak-status`（核心字段）：
  ```json
  {
    "makeup_cards_available": 6,
    "streak_days": 66,
    "streak_start_date": "2026-10-09"
  }
  ```
- `GET /api/v1/emby/me`：
  - 有 Emby 账号（正常）：`{"is_bound": true, "status": "ACTIVE", "is_banned": false, "is_admin_disabled": false, "archived_at": null, "emby_username": "***", "emby_user_id": "***", "user_status": "ACTIVE"}`
  - 无 Emby 账号：`{"is_bound": false, "status": null, "is_banned": false, "is_admin_disabled": false, "archived_at": null, "emby_username": null, "emby_user_id": null, "user_status": "ACTIVE"}`

---

## 6. 通知字段映射与补查方案

| `CheckinResult` 字段 | 数据来源 | 备注 |
|---|---|---|
| `status` | `GET /economy/check-in/status` 与 `POST /economy/check-in` | 精确区分 `SUCCESS` / `ALREADY_SIGNED` / `FAILED` / `ERROR` / `TIMEOUT` / `UNKNOWN` |
| `points_earned` | `POST /economy/check-in` 中的 `paper_reward` | 仅首次签到成功时填充（含 `0`） |
| `total_points` | 优先取 `POST /economy/check-in` 中的 `paper_balance`；已签到分支由 `GET /wallets/me` 的 `paper_balance` 补全 | 始终展示当前纸币余额 |
| `points_unit` | 固定 `"纸币"` | 与站点 `/economy/branding` 的 `currency_name` 一致 |
| `extra_info["活力值"]` | 签到成功取 `ap_balance`（若 `ap_granted > 0` 则附 `(+X)`）；已签到取 `/wallets/me` 的 `ap_balance`，按 `X/14` 展示 | 核心保号指标，一眼判断是否接近停机阈值 |
| `extra_info["连签"]` | 签到成功取 `streak_days`；已签到由 `/economy/check-in/streak-status` 补全，格式 `N天` | 便于跟踪 3/7/15/30/60/100/233/1000 天连签里程碑 |
| `extra_info["里程碑"]` | 仅首次签到返回非空 `streak_rewards` 时展示 | 提示达成了连签里程碑奖励 |
| `extra_info["Emby"]` | 由 `GET /emby/me` 补全：正常开通且健康时不赘述；未开通显示 `"未开通"`；欠费停机/封存/封禁/禁用时给出明确状态告警 | 兼顾无 Emby 账号与有 Emby 账号两种形态 |
| `message` | 精炼中文摘要（如 `打卡成功 (+6 纸币, +1 活力值)` 或 `今日已完成打卡`），保留给日志与控制台排查 | 不拼入 Telegram 推送卡片 |

- **可选配置与容错策略**：
  - `options.auth_mode`：`"auto"`（默认，优先 `/checkin` 链接令牌，失败自动降级 TMA）| `"bind"`（严格仅用 `/checkin`）| `"tma"`（仅用 Mini App）；
  - `options.api_base`：可选覆盖默认 REST API 基址（未来站点换域名时无需改代码）；
  - `options.enrich_info`：默认 `true`，设为 `false` 可跳过 `streak-status` 与 `emby/me` 额外查询；
  - 每次只读补查独立捕获异常并静默降级，绝不影响主签到成功状态。
