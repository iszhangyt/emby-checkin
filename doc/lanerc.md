# Lanerc 外部 HTTP 签到服务文档

## 1. 基本信息

| 项目 | 值 |
|---|---|
| 服务名称 | Lanerc |
| 处理器注册名 (`handler`) | `lanerc` |
| 所属通道 | `http`（独立外部 HTTP 服务，不依赖 Telegram 账号） |
| 所属基类 | `BaseHttpHandler` |
| 每日签到规则 | 每日最多 3 次，每次 +5 金币（满额 +15 金币），每次间隔 40 秒 |
| 积分单位 | `金币` |
| 是否查询余额 | 否（余额接口响应加密，暂不查询，仅累计本次获得金币与进度） |

---

## 2. 配置示例（`config.yaml`）

配置在顶层 `external_services` 下，只需提供 `baseurl` 与 `authorization` 两项：

```yaml
external_services:
  - name: "Lanerc"
    handler: "lanerc"
    enabled: true
    options:
      baseurl: "https://api777.jngaoke.cn"
      authorization: "***"
```

---

## 3. 接口协议与真实脱敏响应样本

### 3.1 签到请求

- **URL**：`POST {baseurl}/app/user/coins`（实测不带 `?sign` 查询参数可直接请求成功）
- **Headers**：
  - `User-Agent: Dart/3.9 (dart:io)`
  - `Content-Type: application/json; charset=utf-8`
  - `Accept-Encoding: gzip`
  - `Authorization: ***`
- **Body**：`{}`

### 3.2 签到成功

- HTTP 200：
```json
{"code": 201, "data": "***", "msg": "Success"}
```

### 3.3 今日次数达上限

```json
{
  "code": 400,
  "data": "",
  "msg": "今天已完成3次任务，明天再来吧～"
}
```

### 3.4 认证失败

```json
{
  "code": 401,
  "data": "",
  "msg": "无权限"
}
```

---

## 4. 状态机与通知字段映射

| 场景 | 返回状态 | `points_earned` | `extra_info` | 间隔行为 |
|---|---|---|---|---|
| 连续 3 次全部成功 | `SUCCESS` | `15` | `{"进度": "3/3次"}` | 第 1、2 次后各等 40 秒，第 3 次后不等待 |
| 先成功 N 次后触发上限 | `SUCCESS` | `N * 5` | `{"进度": "本次+N次(今日已满3次)"}` | 触发上限立即退出，不再等待 |
| 第 1 次即触发今日上限 | `ALREADY_SIGNED` | `None` | `{"进度": "今日已满3次"}` | 立即退出，不等待 |
| 认证失败（`code=401`/无权限） | `FAILED` | 部分成功时保留，否则 `None` | 部分成功时保留进度 | 立即退出，不等待 |
| 中途超时 / 5xx / 未知结构 | `TIMEOUT` / `ERROR` / `UNKNOWN` | 部分成功时保留，否则 `None` | 部分成功时保留进度 | 立即退出，不兜底假成功 |
