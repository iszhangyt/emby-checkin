# 2DFan 外部 HTTP 签到服务文档

## 1. 基本信息

| 项目 | 值 |
|---|---|
| 服务名称 | 2DFan |
| 处理器注册名 (`handler`) | `2dfan` |
| 源码模块位置 | `src/autosignin/services/http/twodfan.py`（Python 模块名不能以数字开头） |
| 所属通道 | `http`（独立外部 HTTP 服务，不依赖 Telegram 账号） |
| 所属基类 | `BaseHttpHandler` |
| 默认 API 网关 | `https://api-gate-v2.acghost.vip` |
| 认证模式 | 支持 **Cookie 直签（推荐，零登录）**、**账密登录** 及 **Cookie 优先 + 401 回退账密** |
| 积分单位 | `积分` |
| 是否需要 AI | 否（无验证码） |
| 实测日期 | 2026-12-15（完成登录、纯 `_project_hgc_session` Cookie 直签、重复签到、总积分与连续/累计签到补查现场实测；首次签到成功分支参考同日接口实测样本） |

---

## 2. 配置示例（`config.yaml`）

配置在顶层 `external_services` 下。**推荐 Cookie 直签模式**（免去每日重复登录，且便于测试会话 Cookie 有效期）：

```yaml
external_services:
  - name: "2DFan"
    handler: "2dfan"
    enabled: true
    options:
      signing_key: "***"
      # 方式 A：Cookie 直签（支持 "_project_hgc_session=..."、完整 Cookie 串或仅填裸值）
      cookie: "_project_hgc_session=***"
      # 可选：填了 user_id 即可在 Cookie 模式下补查总积分、连续签到与等级；不填仅跳过补查
      user_id: 123456

      # 方式 B（可选）：若不填 cookie，或希望在 cookie 过期（401）时自动回退登录，可填写账密
      # username: "***"
      # password: "***"

      # 其他可选配置：
      # base_url: "https://api-gate-v2.acghost.vip"   # 默认官方 API 网关（兼容 baseurl 别名）
      # enrich_info: true                             # 签到后调用 /api/users/{id} 补全总积分与签到统计
      # fetch_access_token: false                     # 默认关闭（实测签到/登录/查信息均不校验 AT）
      # signature_retries: 1                          # 遇偶发 403 Invalid signature 时重算签名重试次数
```

> **安全说明**：文档、源码与单元测试中均不包含账号密码、Cookie 与 `signing_key` 明文；请在本地 `config.yaml`（已被 `.gitignore` 忽略）中填写实际凭据。

---

## 3. 接口协议与签名机制

### 3.1 通用签名请求头

需签名接口统一携带以下请求头：

| 请求头 | 值 | 说明 |
|---|---|---|
| `X-App-Id` | `app2dfan_official` | 固定值 |
| `X-Api-Version` | `2` | 固定值 |
| `X-Timestamp` | 秒级 Unix 时间戳字符串 | 每次请求动态生成 |
| `X-Nonce` | 8 位字母数字随机串 | 每次请求动态生成 |
| `X-Signature` | 64 位小写十六进制 | `HMAC-SHA256(signing_key, payload)` |
| `Content-Type` | `application/json` | JSON 请求体 |
| `Accept` | `application/json` | 期望 JSON 响应 |
| `Cookie` | `_project_hgc_session=***` | 登录态主凭证（2026-12-15 实测仅带此 Cookie 即可完成签到与查用户信息，无需 32 位辅助 Cookie 与 AT） |
| `Access-Token` | 可选 | 默认不请求；设为 `fetch_access_token: true` 时由 `POST /api/static/token` 获取 |

签名原文（5 行，无参数时第 5 行为空）：

```text
{METHOD}
{PATH}
{TIMESTAMP}
{NONCE}
{SORTED_PARAMS}
```

- `{PATH}` 仅取 `/api/...` 路径，不含域名与查询串；
- `{SORTED_PARAMS}` 将请求体参数按 key 字典序拼接为 `k=v&k=v`（**不做 URL 编码**；已于 2026-12-15 实测含 `!`、`.`、`@` 的密码原样拼接签名通过）。

### 3.2 核心接口清单

| 接口 | 方法与路径 | 需签名 | 需 Cookie | 作用 |
|---|---|---|---|---|
| 签到（核心） | `POST /api/checkins` | 是 | 是 | 执行每日签到 |
| 用户信息补查 | `GET /api/users/{id}` | 是 | 是（仅本人） | 补查当前总积分、连续签到天数、累计签到次数与等级 |
| 登录（账密/回退） | `POST /api/users/sign_in` | 是 | 否 | 账密模式或 Cookie 401 回退时获取新会话 Cookie 与 `id` |
| 获取 AT（可选） | `POST /api/static/token` | 否（仍带签名） | 否 | 获取临时 `Access-Token`（默认关闭，开启后失败不影响主流程） |

---

## 4. 各状态真实响应样本（已脱敏）

### 4.1 首次签到成功（参考 2026-12-15 实测样本）

- HTTP 200（`points >= 1`）：

```json
{"points": 1, "serial_checkins": 1, "checkins_count": 1}
```

### 4.2 今日已签到（2026-12-15 现场纯 Cookie 实测）

- HTTP 200（`points == 0`，注意 `checkins_count` 与 `serial_checkins` 均为 0，非真实统计值）：

```json
{"points": 0, "checkins_count": 0, "serial_checkins": 0}
```

### 4.3 用户信息补查（2026-12-15 现场纯 Cookie 实测，已脱敏）

- `GET /api/users/***` -> HTTP 200：

```json
{
  "id": "***",
  "name": "***",
  "avatar_url": "***",
  "created_at": "2024年06月18日",
  "points": 1951,
  "reputation": -1,
  "grade_i18n": "新人",
  "checkins_count": 894,
  "serial_checkins": 68,
  "checkin_rank": 696
}
```

### 4.4 Cookie 有效期说明（2026-12-15 实测观察）

- 登录下发的 `_project_hgc_session` 为 Rails 加密会话 Cookie（`path=/; HttpOnly; SameSite=Lax`，**无 `Expires` 属性**），另一个 32 位十六进制辅助 Cookie 当天午夜过期但签到与查信息实测不依赖它；
- 每次请求响应会附带 `Set-Cookie` 刷新密文，旧密文在服务端未轮换密钥/未登出前的实际最长有效期待长期观察验证（仅填 `cookie` 时一旦失效将明确收到 `HTTP 401` 并提示更新 `options.cookie`）。

### 4.5 认证与签名错误响应

| HTTP | 场景 | 响应体 | 处理器行为 |
|---|---|---|---|
| 401 | Cookie 失效 / 未登录 | `{"message": ["请先登录"]}` | 仅配 Cookie 时直接返回 `FAILED` 提示更新 `options.cookie`；同时配了账密时自动回退登录并重签 |
| 403 | 签名头缺失或签名错误 | `{"error": "Signature verification failed", "message": "Invalid signature"}` | 命中 `Invalid signature` 时间隔 2 秒刷新时间戳与 Nonce 重试（默认 1 次）；耗尽后返回 `FAILED` |
| 422 | 账号或密码错误（账密模式） | `{"message": ["用户名或密码错误。"], "success": false}` | 直接返回 `FAILED`，不重试 |
| 5xx | 服务端临时故障 | 任意 | 返回 `ERROR` |
| 其他未知结构 | 200 但缺 `points` 或非预期格式 | 任意 | 严格返回 `UNKNOWN`，绝不兜底报成功 |

---

## 5. 状态机与通知字段映射

| `CheckinResult` 字段 | 数据来源 | 备注 |
|---|---|---|
| `status` | 签到/登录响应判定 | 精确区分 `SUCCESS` / `ALREADY_SIGNED` / `FAILED` / `ERROR` / `TIMEOUT` / `UNKNOWN` |
| `points_earned` | 签到响应 `points`（仅当 `> 0`） | 首次签到成功时填入 |
| `total_points` | `/api/users/{id}` 的 `points` | 当前总积分；未填 `user_id`（纯 Cookie）或补查失败时为 `None` |
| `points_unit` | 固定 `"积分"` | — |
| `extra_info["连续签到"]` | 优先 `/api/users/{id}` 的 `serial_checkins`，缺失时回退首次签到响应值 | 格式化为 `"{N}天"`；重复签到响应里的 `0` 绝不写入 |
| `extra_info["累计签到"]` | 优先 `/api/users/{id}` 的 `checkins_count`，缺失时回退首次签到响应值 | 格式化为 `"{M}次"`；重复签到响应里的 `0` 绝不写入 |
| `extra_info["等级"]` | `/api/users/{id}` 的 `grade_i18n` | 如 `"新人"` |
| `message` | 简明流程结果摘要（不含任何凭据） | 供日志与控制台排查 |

- **Cookie 隔离**：流程开始前、签到与补查之间（Cookie 模式）以及 `finally` 中均调用 `clear_domain_cookies(base_url)`，避免多账号共享连接池或服务端回写的 `Set-Cookie` 相互串扰。
- **补查容错**：`/api/users/{id}` 补查异常或超时静默降级，绝不覆盖主签到成功/已签到状态。
