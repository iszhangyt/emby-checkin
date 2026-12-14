# Nebula Emby 签到服务文档

## 1. 基本信息

| 项目 | 值 |
|---|---|
| 服务名称 | Nebula Emby（星云） |
| 处理器注册名 (`handler`) | `nebula` |
| 机器人用户名 | `@Nebula_Account_bot` |
| 机器人简介 | `🌏 本服务为 @Nebula_Media专属用户面板 / 请先发送/start注册后再使用用户面板 / 📚 疑问请查阅星云官方Wiki https://wiki.nebula-media.org/` |
| Mini App / API 基址 | `https://web.nebula-media.org`（REST API 前缀 `/api/v1`） |
| 所属交互模式 | Telegram Mini App 认证 + HTTP API 型（`MiniAppApiFlow`） |
| 是否需要 AI | 否（无图形验证码、无 Turnstile/人机挑战） |
| 积分单位 | `牛币` |
| 签到重置周期 | **固定次日 UTC 00:00**（即北京时间 **08:00**，非 +24h，已现场实测确认），服务端时间戳按 UTC 返回 |
| 探测日期 | 2026-12-14（重构版前后端全链路实测闭环：机器人命令、`/start` 面板、未签到与已签到 `/api/v1/tg/info`、`/api/v1/guest/config`、首次签到成功、签到后余额实时回查与重复签到均已现场验证） |

---

## 2. 官方命令与功能说明

通过 `users.GetFullUser` 读取到的官方注册命令、Bot 菜单按钮及实测效果如下：

| 入口 / 命令 | 官方描述 | 实测响应方式与效果 | 安全等级 |
|---|---|---|---|
| `/start` | `注册账户` | 秒回一条**带图片**欢迎面板消息，附带 1 个 `web_app` 内联按钮 `查看信息`（`https://web.nebula-media.org/`）；不会自动删除历史消息 | ✅ 安全（未注册账号需先 `/start` 注册） |
| `/code` | `使用邀请码` | 邀请码注册/写操作入口，**未触发** | ⚠️ 写操作入口 |
| Bot Menu Button | `面板`（`BotMenuButton`） | 直接打开 Mini App `https://web.nebula-media.org/`，可通过 `messages.RequestWebView(..., from_bot_menu=True)` 静默获取 `tgWebAppData`（`initData`） | ✅ **签到核心入口（无需发送聊天消息）** |

> **关键行为特征**：
> 1. 机器人本身仅提供 Mini App 入口，所有账号信息查询、每日签到、续费与 Emby 管理全部在 Mini App（Nebula Dashboard 重构版）中通过 REST API 完成；
> 2. 经实测，无需向机器人发送 `/start`，直接调用 `RequestWebView(url="https://web.nebula-media.org", from_bot_menu=True)` 即可获取有效的 `tgWebAppData` 作为请求头 `X-InitData` 鉴权；
> 3. 经实测确认，签到成功后 `@Nebula_Account_bot` **不会**主动向 Telegram 私聊推送通知消息，因此处理器保持 `mark_read_on_finish = False` 即可；
> 4. 后端返回的 `next_check_in`、`expire_time`、`last_play_history.play_time` 均为 **UTC 时间**（Go 后端未签到时 `next_check_in` 会返回带 8~9 位小数秒的 RFC3339Nano 当前服务器时间如 `2026-12-14T09:44:09.44685272Z`，签到后立刻推进至固定次日 `YYYY-MM-DDT00:00:00Z`），解析时需兼容任意位数小数秒并转为本地时区展示。

---

## 3. 面板结构、按钮与 API 地图

### 3.1 `/start` 主面板（脱敏）

- **消息类型**：带图片消息（`MessageMediaType.PHOTO`）
- **文本结构**：
  ```text
  ▎欢迎使用 Nebula-Emby！
  在下面选择要进行的操作
  ```
- **内联按钮清单**：

| 行/列 | 按钮文案 | 类型 | 目标 URL | 备注 |
|---|---|---|---|---|
| 0, 0 | `查看信息` | `web_app` | `https://web.nebula-media.org/` | 打开 Nebula Dashboard Mini App |

### 3.2 Mini App 核心 API 地图（`https://web.nebula-media.org`）

| 方法 | 路径 | 鉴权 | 用途与安全级别 |
|---|---|---|---|
| `GET` | `/api/v1/guest/config` | 无需鉴权 | 获取站点全局配置（`enable_checkin`、`enable_renew`、`renewal_balance`、`announcement` 等）（✅ 安全只读） |
| `GET` | `/api/v1/tg/info` | `X-InitData` | 获取用户完整信息：牛币余额、签到状态、下次签到时间、Emby 开通/到期/恢复/冻结状态、VIP 标记（✅ 安全只读） |
| `POST` | `/api/v1/tg/checkin` | `X-InitData` | **执行每日签到**（无请求体，核心写操作） |
| `GET` | `/api/v1/user/servers` | `X-InitData` | 获取 Emby 服务器线路连接信息（含线路地址，签到无需调用） |
| `GET` | `/api/v1/user/invite-codes` | `X-InitData` | 查询用户邀请码列表（只读，签到无需调用） |
| `POST` | `/api/v1/user/emby` | `X-InitData` | ⛔ 启用/恢复 Emby 账号（写操作，**严禁调用**） |
| `POST` | `/api/v1/tg/renew` | `X-InitData` | ⛔ 使用牛币续费 Emby（默认 80 牛币/月，不可撤回消费，**严禁调用**） |
| `POST` | `/api/v1/vip/renew` | `X-InitData` | ⛔ VIP 续费码续费（写操作，**严禁调用**） |
| `*` | `/api/v1/admin/*` | `X-InitData` | ⛔ 管理员接口（**严禁调用**） |

---

## 4. 签到流程与状态机

### 4.1 账号状态与保号语义（来源：重构版前端源码 + 现网 `/api/v1/tg/info`）

- **账号冻结**：`disabled == true` 时面板显示 `冻结`（正常为 `可用`）；
- **Emby 状态判定优先级**：
  1. `!has_plan && !has_emby_account` → `尚未启用`；
  2. `!has_plan && has_emby_account` → `已过期`（若 `can_recover_emby == true` 提示 7 天内可恢复，否则已超恢复期限待自动清理）；
  3. `has_plan && !expire_time` → `永不过期`；
  4. `has_plan && expire_time <= now` → `已过期`；
  5. `has_plan && expire_time > now` → 正常有效，展示到期时间（转换为本地时间）。
- **签到可用性判定**：
  - 后端 `/api/v1/guest/config` 中的 `enable_checkin`（字符串 `"true"` / `"false"` 或布尔值）控制全站是否开放签到；
  - 后端 `/api/v1/tg/info` 返回 `has_check_in` 与 `next_check_in`（重构版前端仅依赖 `next_check_in <= now` 判定按钮可用性，为防止未来移除 `has_check_in`，客户端需兼容两者的联合判断）。

### 4.2 签到状态机

1. **获取 Mini App 凭证**：通过 `BotSession.request_web_app_init_data("https://web.nebula-media.org", from_bot_menu=True)` 获取实时有效的 `tgWebAppData`。获取失败返回 `ERROR`。
2. **查询账号信息与签到状态**：调用 `GET /api/v1/tg/info`（携带 `X-InitData`）：
   - 超时 → 返回 `TIMEOUT`；
   - HTTP 429 → 返回 `FAILED`（触发频率限制）；
   - HTTP 400 / 401 / 403 且含业务 `message`（如 `sign is missing`、未注册提示）→ 返回 `FAILED`；
   - HTTP 200 但 `code != 200` 或 `data` 非字典对象 → 返回 `FAILED` / `UNKNOWN`；
   - 判定已签到（`has_check_in is True`，或 `has_check_in` 缺失且 `next_check_in` 晚于当前 UTC 时间超过 5 秒时钟漂移容差）→ 返回 `ALREADY_SIGNED`，携带余额、本地化下次签到时间、到期/账号状态等 `extra_info`。
3. **可选预查全站签到开关**（`GET /api/v1/guest/config`，默认开启，可通过 `options.check_guest_config: false` 关闭）：
   - 仅在确定“尚未签到”准备发起 `POST` 前执行；
   - 若明确返回 `enable_checkin == false` → 直接返回 `FAILED`（`站点暂未开放签到`），避免盲发 POST 报错；
   - 若该只读配置接口超时或异常 → 静默忽略并继续尝试签到。
4. **执行签到**：调用 `POST /api/v1/tg/checkin`（`Content-Length: 0`，**禁用状态码自动重试 `retry_on_status=False`**，防止重复提交或把业务 500 反复重试触发 429）：
   - 超时 → 返回 `TIMEOUT`；
   - HTTP 429 → 返回 `FAILED`（触发频率限制）；
   - **HTTP 200 且 `code == 200`**：校验 `data` 为字典且包含可解析整数 `coin`：
     - 合法 → 判定 `SUCCESS`；随后刷新一次 `GET /api/v1/tg/info`（失败静默降级，绝不影响 `SUCCESS`）更新最新余额、`next_check_in` 与账号状态；
     - 缺失 `coin` 或结构无法识别 → 返回 `UNKNOWN`（绝不兜底假成功）；
   - **HTTP 500（或非 200）且 `message` 包含 `Failed to check in`**：二次调用 `GET /api/v1/tg/info` 核验：
     - 若二次核验确认已签到 → 返回 `ALREADY_SIGNED`（避免并发或临界时间窗口误报失败）；
     - 否则 → 返回 `FAILED`，附带服务端原始 `message`；
   - 其他 HTTP 非 200 / 非 JSON / 非预期业务 `code` → 精确归类为 `FAILED` / `ERROR` / `UNKNOWN`。

---

## 5. 各状态真实响应样本（已脱敏）

### 5.1 用户信息查询 `GET /api/v1/tg/info`（来源：2026-12-14 现场实测，已脱敏）

- **未签到窗口样本（2026-12-14 17:44+08:00 实测，注意 `next_check_in` 为 Go RFC3339Nano 当前服务器 UTC 时间）**：
  ```json
  {
    "code": 200,
    "message": "Success",
    "data": {
      "telegram_id": "***",
      "emby_id": "***",
      "has_emby_account": true,
      "can_recover_emby": false,
      "password": "***",
      "balance": 407,
      "has_plan": true,
      "expire_time": "2027-12-15T13:04:36Z",
      "has_check_in": false,
      "disabled": false,
      "next_check_in": "2026-12-14T09:44:09.44685272Z",
      "is_admin": false,
      "is_vip": false,
      "last_play_history": {
        "title": "***",
        "play_time": "2026-12-02T00:50:24Z"
      }
    }
  }
  ```

- **签到后立刻回查 / 已签到状态样本（`balance` 秒级同步 `407 -> 409`，`next_check_in` 推进至固定次日 UTC `00:00:00Z`）**：
  ```json
  {
    "code": 200,
    "message": "Success",
    "data": {
      "telegram_id": "***",
      "emby_id": "***",
      "has_emby_account": true,
      "can_recover_emby": false,
      "password": "***",
      "balance": 409,
      "has_plan": true,
      "expire_time": "2027-12-15T13:04:36Z",
      "has_check_in": true,
      "disabled": false,
      "next_check_in": "2026-12-15T00:00:00Z",
      "is_admin": false,
      "is_vip": false,
      "last_play_history": {
        "title": "***",
        "play_time": "2026-12-02T00:50:24Z"
      }
    }
  }
  ```

### 5.2 全站配置查询 `GET /api/v1/guest/config`（来源：2026-12-14 现场实测，已脱敏）

```json
{
  "code": 200,
  "message": "Success",
  "data": {
    "ad": "true",
    "announcement": "Nebula Dashboard重构版本前后端上线啦！",
    "channel_link": "https://t.me/Nebula_Media",
    "create_credit": "2000",
    "docs_link": "https://wiki.nebula-media.org",
    "enable_checkin": "true",
    "enable_credit_register": "false",
    "enable_global_register": "true",
    "enable_invite": "false",
    "enable_invite_register": "true",
    "enable_public_register": "false",
    "enable_renew": "true",
    "group_link": "https://t.me/NebulaMediaUser",
    "invite_credit": "1000",
    "invite_limit": "0",
    "renewal_balance": "80"
  }
}
```

### 5.3 首次签到成功 `POST /api/v1/tg/checkin`（来源：2026-12-14 17:44+08:00 现场实测确认，HTTP 200）

```json
{
  "code": 200,
  "message": "Success",
  "data": {
    "coin": 2
  }
}
```

- **实测要点**：返回体仅含 `data.coin`（不返回最新 `balance` 与 `next_check_in`）；紧接调用 `GET /api/v1/tg/info` 余额实时由 `407` 变为 `409`、`next_check_in` 同步变为 `"2026-12-15T00:00:00Z"`，且 Bot 私聊无推送消息。
- **前端成功提示语（源码确认）**：`今日份的奖励已到帐: ${e.data.coin}牛币。`，随后自动刷新 `/api/v1/tg/info`。

### 5.4 重复签到 `POST /api/v1/tg/checkin`（来源：2026-12-14 现场实测，HTTP 500）

```json
{
  "code": 500,
  "message": "Failed to check in",
  "data": null
}
```

### 5.5 认证缺失 / 无效签名 `GET /api/v1/tg/info`（来源：2026-12-14 现场实测，HTTP 400）

```json
{
  "code": 400,
  "message": "sign is missing",
  "data": null
}
```

### 5.6 触发频率限制（来源：前端 `beforeError` 钩子确认，HTTP 429）

- 前端识别 `response.status === 429` 时提示 `"请求达到频率限制，请稍后重试。"` 并跳转 `/forbidden`。

---

## 6. 通知字段映射与补查方案

| `CheckinResult` 字段 | 数据来源 | 备注 |
|---|---|---|
| `status` | `/api/v1/tg/info`、`/api/v1/guest/config` 与 `/api/v1/tg/checkin` | 精确区分 `SUCCESS` / `ALREADY_SIGNED` / `FAILED` / `ERROR` / `TIMEOUT` / `UNKNOWN` |
| `points_earned` | `POST /api/v1/tg/checkin` 的 `data.coin` | 仅首次签到成功时有值 |
| `total_points` | 签到成功优先取签到后刷新 `/api/v1/tg/info` 的 `data.balance`（刷新失败时不误用旧余额）；已签到直接取预查的 `data.balance` | 展示当前最新牛币余额 |
| `points_unit` | 固定 `"牛币"` | 与前端文案 `Nebula牛币` 一致 |
| `extra_info["下次签到"]` | `data.next_check_in`（UTC ISO 8601 转本地时区 `YYYY-MM-DD HH:MM`） | 清晰标明本地刷新时间（如北京时间 `08:00`），避免 UTC 误解 |
| `extra_info["到期"]` | 基于 `has_plan`、`has_emby_account`、`can_recover_emby`、`expire_time` 计算 | 正常有效展示本地 `YYYY-MM-DD HH:MM`；无到期时间展示 `永不过期`；过期区分 `已过期(7天内可恢复)` / `已过期` |
| `extra_info["Emby"]` | 仅当 `!has_plan && !has_emby_account` 时填入 `"尚未启用"` | 正常开通时不赘述 |
| `extra_info["状态"]` | 仅当 `disabled == true` 时填入 `"已冻结"` | 正常可用时不赘述，异常时醒目告警 |
| `message` | 精炼中文摘要（如 `签到成功 (+2 牛币)` 或 `今日已签到，下次签到时间: 2026-12-15 08:00`） | 保留给日志与控制台排查，不拼入 Telegram 推送卡片 |

- **隐私保护**：绝不将 `telegram_id`、`emby_id`、`password`、`last_play_history.title` 或 `X-InitData` 写入 `extra_info`、通知卡片或常规日志。
- **可选配置与容错策略**：
  - `options.api_base` / `options.web_app_url`：可选覆盖默认基址（未来站点换域名时无需改代码）；
  - `options.check_guest_config`：默认 `true`，设为 `false` 可跳过未签到时的 `/api/v1/guest/config` 预查；
  - `options.enrich_info`：默认 `true`，设为 `false` 可精简账号附加字段（仅保留 `下次签到`）并跳过签到后多余状态渲染；
  - 签到成功后的 `/api/v1/tg/info` 余额与状态刷新失败时静默降级，绝不覆盖主签到 `SUCCESS` 状态。
