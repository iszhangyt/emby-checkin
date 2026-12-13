"""AI 视觉识别模块单元测试（MIME 自动识别、5xx 重试与异常响应校验）。"""
import json

import httpx
import pytest

from autosignin.core.http_client import RetryAsyncClient
from autosignin.providers.vision import OpenAIVisionRecognizer, VisionError


async def test_openai_vision_detects_jpeg_mime_and_retries_503() -> None:
    captured_payloads: list[dict] = []
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        captured_payloads.append(json.loads(request.content.decode("utf-8")))
        if call_count == 1:
            return httpx.Response(503, text="temporary unavailable")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "  视频网站  "}}]},
        )

    transport = httpx.MockTransport(handler)
    http = RetryAsyncClient(timeout=5, max_retries=2, backoff_base=0.01)
    http._client = httpx.AsyncClient(transport=transport)

    recognizer = OpenAIVisionRecognizer(
        api_key="test-key",
        api_base="https://mock.ai/v1",
        model="test-vision",
        http_client=http,
    )

    fake_jpeg = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
    result = await recognizer.recognize(fake_jpeg, "识别图片", options=["视频网站", "购物网站"])
    await http.aclose()

    assert result == "视频网站"
    assert call_count == 2
    image_url = captured_payloads[0]["messages"][0]["content"][1]["image_url"]["url"]
    assert image_url.startswith("data:image/jpeg;base64,")
    text_prompt = captured_payloads[0]["messages"][0]["content"][0]["text"]
    assert "视频网站、购物网站" in text_prompt


async def test_openai_vision_raises_on_malformed_response() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": True})

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    recognizer = OpenAIVisionRecognizer(api_key="k", api_base="https://mock.ai/v1", http_client=http)

    with pytest.raises(VisionError):
        await recognizer.recognize(b"\x89PNG\r\n\x1a\nabc", "prompt")

    await http.aclose()


async def test_openai_vision_raises_on_non_json_200_response() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>502 Bad Gateway</html>")

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    recognizer = OpenAIVisionRecognizer(api_key="k", api_base="https://mock.ai/v1", http_client=http)

    with pytest.raises(VisionError, match="非 JSON"):
        await recognizer.recognize(b"\x89PNG\r\n\x1a\nabc", "prompt")

    await http.aclose()
