# Emby 自动签到 - 项目记录

> 此文档记录项目实现情况，便于后续继续开发时参考。

## 项目概述

为多 Telegram 账号、多 Emby 服务器构建可扩展的自动签到框架。

## 技术栈

- **Python 3.10+**
- **Pyrogram** - Telegram MTProto 客户端库
- **PyYAML** - 配置文件解析
- **httpx** - 异步 HTTP 客户端（用于 AI API 调用）

## 目录结构

```
emby-signin/
├── src/
│   ├── config.py           # 配置加载
│   ├── telegram_client.py  # Telegram 客户端封装
│   ├── base_handler.py     # 签到处理器基类
│   ├── registry.py         # 处理器注册中心
│   ├── result.py           # 签到结果数据结构
│   ├── notifier.py         # 签到结果推送
│   ├── image_recognizer.py # AI 图像识别模块
│   └── handlers/           # 各 Emby 服签到实现
│       ├── zdz.py          # 终点站 Emby
│       ├── shrek.py        # Shrek Emby
│       ├── tanhua.py       # 探花 Emby
│       ├── lily.py         # Lily Emby
│       ├── nebula.py       # Nebula Emby
│       └── peach.py        # Peach Emby
├── doc/                    # 签到流程文档
│   ├── zdz.md              # 终点站签到流程
│   ├── tanhua.md           # 探花签到流程
│   ├── Nebula.md           # Nebula 签到流程
│   └── peach.md            # Peach 签到流程
├── main.py                 # 主入口
├── config.example.yaml     # 配置文件示例
└── requirements.txt
```

## 核心设计

### 签到处理器机制

1. 每种 Emby 服需创建一个处理器类，继承 `BaseSigninHandler`
2. 使用 `@register_handler("name")` 装饰器注册
3. 配置文件中通过 `handler: "name"` 指定使用哪个处理器

### 添加新的 Emby 服签到

1. 在 `src/handlers/` 下创建新文件
2. 继承 `BaseSigninHandler` 并实现 `signin()` 方法
3. 使用装饰器注册

```python
from ..base_handler import BaseSigninHandler
from ..registry import register_handler

@register_handler("example")
class ExampleHandler(BaseSigninHandler):
    async def signin(self):
        # 实现签到流程
        pass
```

## 已实现的签到处理器

### 终点站 Emby (`zdz`)

| 项 | 值 |
|---|---|
| 处理器名 | `zdz` |
| 机器人 | `@EmbyPublicBot` |
| 命令 | `/checkin` |
| 验证方式 | 图片验证码 + 按钮选择 |
| 所需配置 | AI API Key（支持 OpenAI/Gemini） |

**签到流程：**
1. 发送 `/checkin`
2. 机器人返回带图片的验证消息
3. AI 识别图片内容
4. 点击匹配的按钮
5. 返回签到结果（成功/失败/已签到）

### Shrek Emby (`shrek`)

| 项 | 值 |
|---|---|
| 处理器名 | `shrek` |
| 机器人 | `@shrekpublic_bot` |
| 命令 | `/start` |
| 验证方式 | 无验证，直接签到 |
| 所需配置 | 无 |

**签到流程：**
1. 发送 `/start` 调出面板
2. 点击"签到"按钮
3. 直接签到成功

### 探花 Emby (`tanhua`)

| 项 | 值 |
|---|---|
| 处理器名 | `tanhua` |
| 机器人 | `@TanhuaTvBot` |
| 命令 | `/start` |
| 验证方式 | GIF 验证码 + 按钮选择 |
| 所需配置 | AI API Key |

**签到流程：**
1. 发送 `/start` 调出面板
2. 点击"个人信息"按钮
3. 点击"签到"按钮
4. AI 识别 GIF 验证码（多帧合成）
5. 点击匹配的验证码按钮
6. 验证码错误时自动重试（最多 3 次）

**支持的消息模式：**
- 成功: "签到获得积分: X，当前积分: X"
- 已签到: "今日已签到"
- 失败: "验证码错误"

**特性：**
- GIF 动画帧提取和暗化叠加合成
- 消息更新轮询机制（解决网络延迟）
- 验证码失败自动重试（最多 3 次）

### Lily Emby (`lily`)

| 项 | 值 |
|---|---|
| 处理器名 | `lily` |
| 机器人 | `@lilyembybot` |
| 命令 | `/start` |
| 验证方式 | 无验证，直接签到 |
| 所需配置 | 无 |

**签到流程：**
1. 发送 `/start` 调出面板
2. 点击"签到"按钮
3. 直接签到成功（原消息被删除）

**支持的消息模式：**
- 成功: "签到成功 | X 金币，当前持有 | X 金币"
- 已签到: "您今天已经签到过了"（回调弹窗）
- 无权签到: "您无权签到"（回调弹窗）

### Nebula Emby (`nebula`)

| 项 | 值 |
|---|---|
| 处理器名 | `nebula` |
| 机器人 | `@Nebula_Account_bot` |
| 命令 | 无（直接调用 API） |
| 验证方式 | Mini Apps + HTTP API |
| 所需配置 | 无 |

**签到流程：**
1. 通过 RequestWebView 获取 Web App 认证信息
2. 调用 /api/v1/tg/info 检查签到状态
3. 调用 /api/v1/tg/checkin 执行签到

**API 响应：**
- 成功: `{"code":200,"message":"Success","data":{"coin":5}}`
- 已签到: `{"code":500,"message":"Failed to check in","data":null}`

### Peach Emby (`peach`)

| 项 | 值 |
|---|---|
| 处理器名 | `peach` |
| 机器人 | `@peach_emby_bot` |
| 命令 | `/start` |
| 验证方式 | 静态图片验证码 + 发送文本 |
| 所需配置 | AI 配置 |

**签到流程：**
1. 发送 /start 调出面板
2. 点击"签到"按钮
3. 收到验证码图片，AI 识别
4. 直接发送验证码文本（不区分大小写）
5. 验证成功则签到完成

**特点：**
- 验证码错误后可重新签到（最多 3 次）
- 重复签到时消息被修改为"您今天已经签到过了"

## AI 图像识别

模块 `image_recognizer.py` 支持所有兼容 OpenAI 格式的模型：

| 服务 | API Base | 模型示例 |
|------|----------|---------|
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |
| Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.0-flash` |

## 签到类型分类

根据 task.md 描述，目前已知的签到类型：

1. **直接签到型** - 点击签到按钮后直接成功 ✅ (Shrek, Lily)
2. **发送验证码型** - 点击后需发送正确验证码文本 ✅ (Peach)
3. **按钮验证码型** - 点击后消息更新，出现验证码按钮选项 ✅ (终点站, 探花)
4. **图片验证码型** - 需要 AI 识别图片内容 ✅ (终点站, 探花, Peach)
5. **Mini Apps 型** - 通过 Web App API 签到 ✅ (Nebula)

## 更新日志

- **2026-01-11**: 完成项目框架搭建
- **2026-01-11**: 实现终点站 Emby 签到处理器（图片验证码 + AI 识别）
- **2026-01-11**: 实现 Shrek Emby 签到处理器（直接签到型）
- **2026-01-11**: 实现探花 Emby 签到处理器（GIF 验证码 + AI 识别）
- **2026-01-11**: 优化探花处理器：消息更新轮询、验证码重试机制、已签到检测
- **2026-01-11**: 消息推送改用 Bot Token，账号配置支持 enabled 字段
- **2026-01-11**: 实现 Lily Emby 签到处理器（直接签到型）
- **2026-01-12**: 实现 Nebula Emby 签到处理器（Mini Apps + HTTP API）
- **2026-01-12**: 实现 Peach Emby 签到处理器（图片验证码 + 发送文本）

