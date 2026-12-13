# 这只猫 Emby（娘口三三 / ZZM）签到服务文档

## 1. 基本信息

| 项目 | 值 |
|---|---|
| 服务名称 | 这只猫 Emby（娘口三三 / ZZM） |
| 处理器注册名 (`handler`) | `zzm` |
| 机器人用户名 | `@zzmeb_bot`（Bot 显示名：`娘口三三`） |
| Mini App / API 基址 | `https://user.covh.eu.org/mini`（REST API 前缀 `/api`，标题：`这只猫用户中心`） |
| 所属交互模式 | **双通道签到组合型**（Bot 面板算术验证按钮签到 + Mini App Cookie 会话 API 签到，自定义继承 `BaseTelegramHandler`） |
| 是否需要 AI | 否（Bot 侧为纯文本算术验证码，本地解析计算 100% 准确；Mini App 侧无验证码） |
| 积分单位 | `猫币`（注：Mini App 接口文案偶尔写作“积分”，实际与 Bot 侧 `猫币` 共享同一账户余额字段 `score`） |
| 签到重置周期 | 东八区（`Asia/Shanghai`）自然日 `YYYY-MM-DD` |
| 双签到特性 | **官方支持双签到**（前端原文：“机器人和用户中心都能签到，双签猫币一起拿”），实测两通道独立计次、奖励猫币实时累加至同一余额 |
| 探测日期 | 2026-12-14（已完成命令、菜单、Bot 面板首次算术验证签到与重复签到、Mini App 首次签到与重复签到、认证失败及 `/myinfo` 余额同步全链路现场实测） |

---

## 2. 官方命令与功能说明

通过 `users.GetFullUser` 读取到的官方注册命令（`bot_info.menu_button` 为 `null`）及实测效果如下：

| 命令 | 官方描述 | 实测响应方式与效果 | 安全等级 |
|---|---|---|---|
| `/start` | `[私聊] 开启用户面板` | 自动删除用户发出的 `/start` 消息，回复一条带图主面板（含 `🌐 MINIAPP`、`👥 用户功能`、`🌐 服务器`、`🎯 签到` 按钮） | ✅ **Bot 签到入口** |
| `/miniapp` | `[私聊] 打开 Mini App` | 自动删除用户发出的 `/miniapp` 消息，回复纯文本 `点击下方按钮打开 Mini App。` 及 1 个 `web_app` 按钮 `🌐 MINIAPP` | ✅ 安全只读 |
| `/myinfo` | `[用户] 查看状态` | 自动删除用户发出的 `/myinfo` 消息，回复纯文本账号详情（状态/等级、持有猫币、账号名称、到期时间、上次活动、过去30天观看时长） | ✅ **安全只读（可用于降级补查）** |
| `/count` | `[用户] 媒体库数量` | 自动删除用户发出的 `/count` 消息，回复电影/剧集/音乐/总集数统计 | ✅ 安全只读 |
| `/pk` | `[私聊] 人机骰子（猫币）：/pk 金额` | 消费/博弈命令，**未触发** | ⛔ 严禁调用 |
| `/upk` | `[群聊] 邀请用户对赌：回复消息或指定用户ID` | 群聊对赌命令，**未触发** | ⛔ 严禁调用 |
| `/tf` | `[群聊] 转账（10%手续费）：/tf 金额` | 扣款转账命令，**未触发** | ⛔ 严禁调用 |

> **系统异步通知特征**：
> 历史消息观测到机器人会不定时主动推送纯文本系统通知（如 `【到期检测】\n#id*** 续期账户 ***\n在当前时间自动续期30天\n📅实时到期: ...`）。因此发送 `/start` 或 `/myinfo` 等待回复时，必须基于消息水位线与内容/按钮特征进行严格过滤，避免被并发系统推送截胡。

---

## 3. 面板结构、按钮与 API 地图

### 3.1 `/start` 主面板（脱敏）

- **消息类型**：带图片消息（`MessageMediaType.PHOTO`）
- **文本结构**：
  ```text
  ✨ 只有你想见我的时候我们的相遇才有意义

  🍉你好鸭 *** 请选择功能👇

  🌐 使用 MINIAPP 可以求片、工单、商店等。点击下方 MINIAPP 按钮进入。
  ```
- **内联按钮清单**：

| 行/列 | 按钮文案 | 类型 | `callback_data` / `web_app_url` | 点击效果与安全标注 |
|---|---|---|---|---|
| 0, 0 | `🌐 MINIAPP` | `web_app` | `https://user.covh.eu.org/mini` | 打开「这只猫用户中心」Mini App（可动态提取 URL） |
| 1, 0 | `️👥 用户功能` | `callback` | `members` | 弹窗 `✅ 用户界面`，原地编辑为「用户面板」 |
| 1, 1 | `🌐 服务器` | `callback` | `server` | 弹窗 `🌐查询中...`，原地编辑为服务器线路与密码信息页 |
| 2, 0 | `🎯 签到` | `callback` | `checkin` | **触发 Bot 通道签到**（未签到发算术验证新消息；已签到弹终态提示） |

### 3.2 「用户功能」子面板（`callback_data="members"`，脱敏）

- **文本结构**：
  ```text
  ▎欢迎进入用户面板！***

  · 🆔 用户のID | ***
  · 📊 当前状态 | 正常 / LV1
  · 🍒 积分猫币 | 5187
  · 💠 账号名称 | ***
  · 🚨 到期时间 | 2027-01-12 01:30:09

  🌐 使用 MINIAPP 可以求片、工单、商店等。点击下方 MINIAPP 按钮进入。
  ```
- **内联按钮清单**：

| 行/列 | 按钮文案 | 类型 | `callback_data` / `web_app_url` | 安全标注 |
|---|---|---|---|---|
| 0, 0 | `🗑️ 删除账号` | `callback` | `delme` | ⛔ **高危毁灭性按钮，严禁点击** |
| 0, 1 | `⭕ 重置emby密码` | `callback` | `reset` | ⛔ **高危写操作按钮，严禁点击** |
| 1, 0 | `💠 我的设备` | `callback` | `my_devices` | ℹ️ 设备管理（签到无需触碰） |
| 1, 1 | `🌐 MINIAPP` | `web_app` | `https://user.covh.eu.org/mini` | ✅ 打开 Mini App |
| 2, 0 | `♻️ 主界面` | `callback` | `back_start` | ✅ 弹窗 `⭐ 返回start`，原地编辑回主面板 |

### 3.3 「服务器」子面板（`callback_data="server"`，脱敏）

- **文本结构**：
  ```text
  ▎↓目前线路 & 用户密码：***
  主线路：***

  · 🎬 在线 | 12 人

  · 🌏 [2026-12-14 00:52:31]
  ```
- **内联按钮清单**：`🔙 - 用户`（`members`）、`❌ - 上一级`（`back_start`）。

### 3.4 Mini App 核心 API 地图（`https://user.covh.eu.org`）

| 方法 | 路径 | 鉴权方式 | 用途与安全级别 |
|---|---|---|---|
| `POST` | `/api/auth/telegram` | JSON 体 `{"initData": "<tgWebAppData>"}` | 使用 Telegram Mini App 授权数据换取会话 Cookie `qp_session`（✅ 登录入口） |
| `GET` | `/api/user/profile` | Cookie (`qp_session`) | 获取当前用户档案：猫币余额 `score`、今日网页是否已签 `checkedInToday`、到期时间 `expiry`、账号状态 `status`/`statusText`/`expired`、等级与白名单标记（✅ 轻量只读） |
| `GET` | `/api/miniapp/bootstrap/core` | Cookie (`qp_session`) | 页面初始化聚合接口（含 `profile`、`billing`、`store`、`upgrade` 等，体量较大，签到优先用 `/api/user/profile`） |
| `POST` | `/api/user/checkin` | Cookie (`qp_session`)，JSON `{}` | **执行 Mini App 通道每日签到**（幂等安全：重复调用返回 `awardedNow: false`） |
| `POST` | `/api/user/change-password` / `/api/user/reset-safecode` / `/api/store/*` / `/api/user/redeem-code` / `/api/user/auto-renew` / `/api/requests/*` | Cookie (`qp_session`) | ⛔ 涉及改密、消费、购买邀请码、求片或变更设置的写操作，**严禁调用** |

---

## 4. 双签到流程与状态机

### 4.1 通道 A：Bot 面板算术验证签到

1. **调出主面板**：发送 `/start`，等待包含内联按钮的主面板消息（过滤异步纯文本推送）；若面板中存在 `web_app` 按钮，同时提取其 `web_app.url` 供通道 B 复用。
2. **点击 `🎯 签到`（`callback_data="checkin"`）**：
   - **已签到分支**：立即返回回调弹窗 `⭕ 您今天已经签到过了！`，原消息不变、无新消息 → 通道 A 判定 `ALREADY_SIGNED`。
   - **失败/无权分支**：弹窗或回复命中失败正则（如 `无权签到`、`签到失败`）→ 通道 A 判定 `FAILED`。
   - **算术验证分支**：`callback_answer` 为空，机器人发送一条新消息（`🧮 签到验证` + 算术题 `<a op b = ?>` + 4 个 2×2 答案按钮，`callback_data` 为 `checkin:<token>:<index>`）：
     - 本地安全解析算术表达式（支持 `+`、`-`、`*`/`×`/`x`、`/`/`÷` 及全角符号），计算精确整数答案；
     - 按按钮文案 `strip()` **精确相等**匹配目标按钮（防止 `"1"` 误匹配 `"10"`）；
     - 点击目标按钮后，机器人先返回过渡弹窗 `答案正确，正在签到…`（**非终态，不能提前退出**），随后将**原算术题消息原地编辑**为签到成功结果文案并清空按钮；
     - 解析新获得猫币与当前持有猫币 → 通道 A 判定 `SUCCESS`。
   - **答错 / 题目过期 / 无法识别分支**：每题 2 分钟有效且只能选择一次；若出现失败文案返回 `FAILED`，无法识别时返回 `UNKNOWN`（绝不兜底假成功）。
   - **兼容直签分支**：若未来 Bot 取消算术题直接发成功文案，同样走成功文案解析逻辑。

### 4.2 通道 B：Mini App 用户中心 API 签到

1. **静默获取 `initData`**：调用 `BotSession.request_web_app_init_data(web_app_url, from_bot_menu=False)`（注意该机器人无 Bot Menu Button，需传 `from_bot_menu=False`）。
2. **Cookie 鉴权登录**：调用 `POST /api/auth/telegram`（JSON `{"initData": init_data}`，`retry_on_status=False`），校验 `HTTP 200` 且 `ok == true`，显式提取响应 `Set-Cookie` / `cookies` 中的会话 Cookie（如 `qp_session`）存于本次执行的局部变量中，**不写入全局共享 HTTP 客户端 CookieJar**，彻底杜绝多账号串 Cookie。
3. **预查状态与档案**：调用 `GET /api/user/profile`（携带局部 `Cookie` 请求头）：
   - 提取 `profile.score`、`profile.checkedInToday`、`profile.expiry`、`profile.status`/`statusText`/`expired`、`profile.isWhitelist`；
   - 若 `profile.checkedInToday is True` → 通道 B 判定 `ALREADY_SIGNED`。
4. **执行网页签到**：调用 `POST /api/user/checkin`（JSON `{}`，携带局部 `Cookie` 请求头，**`retry_on_status=False`** 防止重复提交）：
   - `HTTP 200` 且 `ok == true` 且 `data` 为字典：
     - `data.awardedNow is True` → 通道 B 判定 `SUCCESS`，`points_earned = data.reward`，`total_points = data.newScore`；
     - `data.awardedNow is False` → 通道 B 判定 `ALREADY_SIGNED`，`total_points = data.newScore`（**不重复计入 `data.reward`**）；
     - 缺失 `awardedNow` 字段 → 返回 `UNKNOWN`。
   - `HTTP 400/401/403/429` 或 `ok == false` 且带 `message` → 返回 `FAILED`；`HTTP >= 500` → 返回 `ERROR`；超时 → 返回 `TIMEOUT`。

### 4.3 双通道结果聚合规则

支持通过 `options.mode` 选择执行模式：`both`（默认，先面板后网页）、`bot`（仅面板）、`miniapp`（仅网页）。

在默认 `both` 模式下：
1. **双通道均成功或已签到**：
   - 任意一方新签成功 → 总体 `SUCCESS`，`points_earned` 为本次实际新获猫币之和（单方新签则仅计新签方），`total_points` 优先取后执行的网页通道最新余额；
   - 双通道均为已签到 → 总体 `ALREADY_SIGNED`，`total_points` 取最新余额；
   - `extra_info["双签"]` 汇总两侧明细（如 `面板+6 / 网页+6`、`面板+6 / 网页已签`、`面板已签 / 网页已签`）。
2. **仅单通道达成目标、另一通道失败/超时/异常/未知（局部失败）**：
   - **绝不掩盖局部失败**：总体状态采用失败通道的严格状态（`FAILED` / `TIMEOUT` / `ERROR` / `UNKNOWN`），`error` 明确指出失败通道与原因；
   - `extra_info["双签"]` 保留真实双侧明细（如 `面板+6 / 网页失败`），便于运维快速定位。
3. **双通道均失败**：
   - 返回主失败状态，`error` 合并展示双侧失败原因。

---

## 5. 各状态真实响应样本（已脱敏）

### 5.1 Bot 面板算术验证题（来源：2026-12-14 现场实测）

```text
🧮 签到验证

4 + 5 = ?

请选择正确答案，答对后完成签到。
题目 2 分钟有效，每题只能选择一次。
```

- 按钮示例：`4`（`checkin:***:0`）、`7`（`checkin:***:1`）、`10`（`checkin:***:2`）、`9`（`checkin:***:3`）。
- 选中正确答案后回调弹窗（过渡提示，非终态）：`答案正确，正在签到…`

### 5.2 Bot 面板首次签到成功（来源：2026-12-14 现场实测 + 历史消息）

原算术验证消息被原地编辑为（按钮清空）：

```text
🎉 签到成功 | 6 猫币
💴 当前持有 | 5193 猫币
⏳ 签到日期 | 2026-12-14
```

- 正则提取规则：
  - 本次获得：`r"签到成功[^\d\n]*(\d+)\s*猫币"`
  - 当前总计：`r"当前持有[^\d\n]*(\d+)\s*猫币"`

### 5.3 Bot 面板重复签到（来源：2026-12-14 现场实测）

点击主面板 `🎯 签到` 后的回调弹窗（原面板不变、无新消息）：

```text
⭕ 您今天已经签到过了！
```

### 5.4 Bot `/myinfo` 状态查询（来源：2026-12-14 现场实测，已脱敏）

```text
· 🍉 TG&名称 | ***
· 🍒 识别のID | ***
· 🍓 当前状态 | 正常 / LV1
· 🍥 持有猫币 | 5199
· 💠 账号名称 | ***
· 🚨 到期时间 | 2027-01-12 01:30:09
· 🔋 上次活动 | 2026-12-01 09:08:41
· 📅 过去30天 | 0 分钟
```

- 识别特征关键字：`("持有猫币", "积分猫币", "当前状态", "识别のID")`（避开“到期时间”，防系统推送误命中）。

### 5.5 Bot 算术题答错 / 超时 / 无权签到（`【待下次实测确认】`）

- 本次实测算术题首次答对、账号有正常权限，未触发答错/无权分支；代码中按通用失败关键词（`答错`、`答案错误`、`验证失败`、`已过期`、`已失效`、`无权签到`、`您无权`、`签到失败`）归类为 `FAILED`，其余未识别文案严格返回 `UNKNOWN`。

### 5.6 Mini App 登录成功 `POST /api/auth/telegram`（来源：2026-12-14 现场实测，已脱敏）

HTTP 200，响应头下发 `Set-Cookie: qp_session=***`：

```json
{
  "ok": true,
  "data": {
    "user": {
      "username": "***",
      "embyid": "***",
      "tg": "***",
      "level": "b",
      "userLevel": "LV1",
      "userLevelLabel": "LV1",
      "canRequest": false,
      "expiry": "2027-01-12 01:30:09",
      "isAdmin": false,
      "role": "user",
      "status": "normal",
      "registrationOnly": false,
      "avatarUrl": "***"
    }
  },
  "message": "OK"
}
```

### 5.7 Mini App 用户档案 `GET /api/user/profile`（来源：2026-12-14 现场实测，已脱敏）

```json
{
  "ok": true,
  "data": {
    "profile": {
      "name": "***",
      "tg": "***",
      "score": 5199,
      "isWhitelist": false,
      "isTestAccount": false,
      "level": "b",
      "userLevel": "LV1",
      "userLevelLabel": "LV1",
      "canRequest": false,
      "expiry": "2027-01-12 01:30:09",
      "status": "normal",
      "statusText": "正常用户",
      "expired": false,
      "checkedInToday": true,
      "coins": 0,
      "avatarUrl": "***"
    }
  },
  "message": "OK"
}
```

### 5.8 Mini App 首次签到成功 `POST /api/user/checkin`（来源：2026-12-14 现场实测）

```json
{
  "ok": true,
  "data": {
    "awardedNow": true,
    "reward": 6,
    "newScore": 5199,
    "businessDay": "2026-12-14",
    "checkinAt": "2026-12-13T16:55:04.453+00:00"
  },
  "message": "签到成功，+6 积分"
}
```

### 5.9 Mini App 重复签到 `POST /api/user/checkin`（来源：2026-12-14 现场实测）

```json
{
  "ok": true,
  "data": {
    "awardedNow": false,
    "reward": 6,
    "newScore": 5199,
    "businessDay": "2026-12-14",
    "checkinAt": "2026-12-13T16:55:04.453+00:00"
  },
  "message": "今天已经签到过了，当前余额已同步"
}
```

### 5.10 Mini App 认证失败 `POST /api/auth/telegram`（来源：2026-12-14 现场实测）

HTTP 400：

```json
{
  "ok": false,
  "message": "Telegram 授权数据无效",
  "code": "invalid_input"
}
```

---

## 6. 通知字段映射与补查方案

| `CheckinResult` 字段 | 数据来源 | 备注 |
|---|---|---|
| `status` | 双通道状态聚合判定 | `SUCCESS` / `ALREADY_SIGNED` / `FAILED` / `ERROR` / `TIMEOUT` / `UNKNOWN`（任一通道失败不假成功） |
| `points_earned` | 通道 A 新获猫币 + 通道 B 新获猫币（仅计实际新签方） | 实测双签首次为 `6 + 6 = 12` |
| `total_points` | 优先取后执行的 Mini App `newScore` / `profile.score`；缺失时取 Bot 签到余额或 `/myinfo` 补查 `持有猫币` | 实时反映双签累加后的最新猫币余额 |
| `points_unit` | 固定 `"猫币"` | 与 Bot 及前端猫币口径一致 |
| `extra_info["双签"]` | 双通道明细汇总（仅 `mode="both"` 时输出） | 例如：`面板+6 / 网页+6`、`面板已签 / 网页已签`、`面板+6 / 网页失败` |
| `extra_info["到期"]` | 优先取 Mini App `profile.expiry`（白名单标注 `白名单`，过期标注 `已过期`）；缺失时由 `/myinfo` 补查 `到期时间` | 保留 `YYYY-MM-DD HH:MM` 精简展示 |
| `extra_info["状态"]` | 仅当账号状态非正常（`status != "normal"` / `expired == true` 或 `/myinfo` 状态非正常）时写入 | 正常时不冗余展示，异常时醒目告警 |
| `message` | 合并保存 Bot 与 Mini App 的简洁原始响应文本 | 保留给日志与控制台排查，不拼入 Telegram 推送卡片 |

- **补查与降级策略**：
  - 默认双签模式下，通道 B 的 `GET /api/user/profile` 已零额外成本提供最新余额、到期时间与账号状态，因此 `post_checkin_enrich` 无需再发 `/myinfo`；
  - 当配置为仅 `bot` 模式，或未拿到 `total_points` / `到期` 字段（如面板重复签到弹窗无余额且关闭了 Mini App）时，`post_checkin_enrich` 自动发送一次 `/myinfo` 补查；
  - 可通过 `options.enrich_info: false` 关闭到期/状态附加字段补全；
  - 任何只读补查失败/超时均静默降级，绝不覆盖主签到结果；
  - 支持 `options.mode`（`both` / `bot` / `miniapp`，默认 `both`）及 `options.web_app_url` / `options.api_base` 覆盖基址。
