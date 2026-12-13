"""
AI 视觉识别模块

定义抽象接口 VisionRecognizer 及 OpenAI 兼容协议实现（适配 OpenAI、Gemini 等）。
特性：
- 自动检测真实图片 MIME 类型；
- 统一超时控制与指数退避重试；
- 与具体验证码业务解耦，提示词与选项匹配由上层流程或服务定制。
"""
import base64
import logging
from abc import ABC, abstractmethod
from typing import Any, Optional, Sequence

from ..core.config import AIConfig
from ..core.http_client import RetryAsyncClient
from .media import detect_image_mime

logger = logging.getLogger(__name__)


class VisionError(RuntimeError):
    """AI 视觉识别调用或响应解析异常"""


class VisionRecognizer(ABC):
    """AI 视觉识别抽象接口"""

    @abstractmethod
    async def recognize(
        self,
        image_data: bytes,
        prompt: str,
        options: Optional[Sequence[str]] = None,
    ) -> str:
        """
        识别图片内容并返回文本结果

        Args:
            image_data: 图片二进制数据
            prompt: 识别提示词
            options: 可选候选列表（传入时将引导模型仅从候选中作答）
        """


class OpenAIVisionRecognizer(VisionRecognizer):
    """兼容 OpenAI Chat Completions Vision 协议的识别器"""

    def __init__(
        self,
        api_key: str,
        api_base: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        timeout: int = 30,
        max_retries: int = 2,
        http_client: Optional[RetryAsyncClient] = None,
    ):
        self.api_key = api_key
        self.api_base = api_base.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries
        self._http_client = http_client

    async def recognize(
        self,
        image_data: bytes,
        prompt: str,
        options: Optional[Sequence[str]] = None,
    ) -> str:
        if not image_data:
            raise VisionError("图片数据为空，无法识别")

        mime_type = detect_image_mime(image_data)
        image_base64 = base64.b64encode(image_data).decode("ascii")

        if options:
            options_text = "、".join(options)
            full_prompt = (
                f"{prompt}\n\n"
                f"请从以下选项中选择最匹配的一个，只回复该选项原文，不要包含任何解释或其他文字：\n"
                f"{options_text}"
            )
        else:
            full_prompt = prompt

        url = f"{self.api_base}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": full_prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{image_base64}"},
                        },
                    ],
                }
            ],
        }

        logger.debug(
            "发起 AI 图像识别: url=%s, model=%s, mime=%s, size=%d bytes",
            url,
            self.model,
            mime_type,
            len(image_data),
        )

        http = self._http_client or RetryAsyncClient(
            timeout=self.timeout,
            max_retries=self.max_retries,
        )
        response = await http.post(url, json=payload, headers=headers)
        if response.status_code >= 400:
            raise VisionError(f"AI 接口返回 HTTP {response.status_code}: {response.text[:200]}")

        try:
            data = response.json()
        except ValueError as exc:
            raise VisionError(f"AI 接口返回非 JSON 响应: {response.text[:200]}") from exc
        content = self._extract_content(data)
        logger.info("AI 图像识别返回: %s", content)
        return content

    @staticmethod
    def _extract_content(data: dict[str, Any]) -> str:
        """从 OpenAI 兼容响应结构中提取回复文本"""
        try:
            choices = data["choices"]
            if not choices:
                raise VisionError("AI 响应 choices 为空")
            raw_content = choices[0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise VisionError(f"AI 响应格式异常: {exc}") from exc

        if isinstance(raw_content, str):
            return raw_content.strip()

        if isinstance(raw_content, list):
            parts = [
                item.get("text", "")
                for item in raw_content
                if isinstance(item, dict) and item.get("type") == "text"
            ]
            return "".join(parts).strip()

        raise VisionError(f"无法解析 AI 响应内容类型: {type(raw_content).__name__}")


def create_vision_recognizer(
    ai_config: AIConfig,
    *,
    fallback_timeout: int = 30,
    max_retries: int = 2,
) -> Optional[VisionRecognizer]:
    """根据配置构建视觉识别器；未配置 api_key 时返回 None"""
    if not ai_config.api_key:
        return None
    return OpenAIVisionRecognizer(
        api_key=ai_config.api_key,
        api_base=ai_config.api_base,
        model=ai_config.model,
        timeout=ai_config.effective_timeout(fallback_timeout),
        max_retries=max_retries,
    )
