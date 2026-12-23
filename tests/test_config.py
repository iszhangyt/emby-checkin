"""配置加载与 Pydantic v2 强校验单元测试。"""
from pathlib import Path

import pytest

from autosignin.core.config import ConfigError, load_config


def test_load_valid_config_and_ai_override(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
settings:
  timeout: 25
  interval: 1.5
  http_retries: 3
  log_level: debug

ai:
  api_key: "global-key"
  api_base: "https://example.com/v1/"
  model: "gemini-2.0-flash"

telegram:
  api_id: 123456
  api_hash: "hash-abc"
  accounts:
    - name: "主账号"
      phone: "+8613800000000"
      session_name: "acc1"
      services:
        - name: "终点站"
          handler: "zdz"
          bot_username: "@EmbyPublicBot"
          options:
            ai:
              model: "gpt-4o-mini"
              timeout: 45

external_services:
  - name: "外部站点"
    handler: "demo_http"
    options:
      url: "https://api.example.com/checkin"

notifications:
  enabled: true
  channels:
    - type: TELEGRAM
      bot_token: "123:ABC"
      target: "999"
""",
        encoding="utf-8",
    )

    cfg = load_config(cfg_file)
    assert cfg.settings.timeout == 25
    assert cfg.settings.log_level == "DEBUG"
    assert cfg.ai.api_base == "https://example.com/v1"
    assert cfg.telegram is not None
    assert cfg.telegram.accounts[0].services[0].bot_username == "EmbyPublicBot"

    # 全局 AI + 局部覆盖合并校验
    resolved_ai = cfg.resolve_ai_config(cfg.telegram.accounts[0].services[0].options)
    assert resolved_ai.api_key == "global-key"
    assert resolved_ai.model == "gpt-4o-mini"
    assert resolved_ai.effective_timeout(cfg.settings.timeout) == 45

    # 多渠道通知扩展属性校验
    channel = cfg.notifications.channels[0]
    assert channel.type == "telegram"
    assert channel.get_option("bot_token") == "123:ABC"
    assert channel.get_option("target") == "999"


def test_load_pure_external_config_without_telegram(tmp_path: Path) -> None:
    cfg_file = tmp_path / "external.yaml"
    cfg_file.write_text(
        """
nslsolver:
  api_key: "global-nsl-key"
  base_url: "https://api.nslsolver.com/solve/"
  timeout: 90

external_services:
  - name: "独立签到"
    handler: "demo_http"
    options:
      nslsolver: "override-nsl-key"
""",
        encoding="utf-8",
    )

    cfg = load_config(cfg_file)
    assert cfg.telegram is None
    assert len(cfg.external_services) == 1
    assert cfg.nslsolver.api_key == "global-nsl-key"
    assert cfg.nslsolver.base_url == "https://api.nslsolver.com"
    resolved = cfg.resolve_nslsolver_config(cfg.external_services[0].options)
    assert resolved.api_key == "override-nsl-key"
    assert resolved.timeout == 90

    # 统一 captcha 配置解析：兼容旧 nslsolver 回退（空串 options.captcha 不屏蔽回退）+ 优先使用 captcha
    cap_fallback = cfg.resolve_captcha_config({"captcha": "   "})
    assert cap_fallback.provider == "nslsolver"
    assert cap_fallback.api_key == "global-nsl-key"

    cap_override = cfg.resolve_captcha_config(
        {"captcha": {"provider": "2captcha", "api_key": "2cap-k", "base_url": "https://api.2captcha.com/createTask/"}}
    )
    assert cap_override.provider == "2captcha"
    assert cap_override.api_key == "2cap-k"
    assert cap_override.effective_base_url() == "https://api.2captcha.com"


def test_missing_config_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nonexistent.yaml")


@pytest.mark.parametrize(
    "yaml_content",
    [
        "",  # 空文件
        "- just\n- a\n- list\n",  # 顶层非映射
        "settings:\n  timeout: 30\n",  # 无任何账号或外部服务
        """
telegram:
  api_id: 0
  api_hash: ""
  accounts:
    - name: "A"
      session_name: "a"
      enabled: true
""",  # 启用账号却缺少凭证
        """
settings:
  log_level: "INVALID_LEVEL"
external_services:
  - name: "S"
    handler: "h"
""",  # 非法日志级别
        """
telegram:
  api_id: 12345
  api_hash: "abc"
  accounts:
    - name: "A"
      session_name: "a"
      services:
        - name: "S"
          handler: "zdz"
          bot_username: "bot"
          options:
            ai:
              timeout: -5
""",  # 单服务 options.ai 非法参数启动期即报错
        """
nslsolver:
  api_key: "k"
  base_url: "https://"
external_services:
  - name: "S"
    handler: "h"
""",  # nslsolver.base_url 缺少主机名启动期即报错
    ],
)
def test_invalid_configs_raise_config_error(tmp_path: Path, yaml_content: str) -> None:
    cfg_file = tmp_path / "bad.yaml"
    cfg_file.write_text(yaml_content, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(cfg_file)
