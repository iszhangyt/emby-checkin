"""
AI 图像识别模块

使用 AI 视觉 API 识别图片内容。
支持 OpenAI Vision API 及所有兼容 OpenAI 格式的模型（如 Gemini、Claude 等）。
"""
import base64
import logging
import httpx
from pathlib import Path
from typing import Optional


logger = logging.getLogger(__name__)


class ImageRecognizer:
    """
    AI 图像识别器
    
    使用 OpenAI Vision API 识别图片内容。
    """
    
    def __init__(
        self,
        api_key: str,
        api_base: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        timeout: int = 30,
    ):
        """
        初始化识别器
        
        Args:
            api_key: API Key
            api_base: API 基础地址，支持自定义：
                - OpenAI: https://api.openai.com/v1
                - Gemini: https://generativelanguage.googleapis.com/v1beta/openai
                - 其他兼容 OpenAI 格式的服务
            model: 使用的模型，如：
                - gpt-4o-mini (OpenAI)
                - gemini-2.0-flash (Gemini)
            timeout: 请求超时时间（秒）
        """
        self.api_key = api_key
        self.api_base = api_base.rstrip("/")
        self.model = model
        self.timeout = timeout
    
    async def recognize_image(
        self,
        image_data: bytes,
        prompt: str,
        options: Optional[list[str]] = None,
    ) -> str:
        """
        识别图片内容
        
        Args:
            image_data: 图片二进制数据
            prompt: 识别提示词
            options: 可选的选项列表，用于限制输出
            
        Returns:
            识别结果文本
        """
        # 将图片转为 base64
        image_base64 = base64.b64encode(image_data).decode("utf-8")
        
        # 构建提示词
        if options:
            options_text = "、".join(options)
            full_prompt = f"{prompt}\n\n请从以下选项中选择最匹配的一个，只回复选项文字，不要有任何其他内容：\n{options_text}"
        else:
            full_prompt = prompt
        
        # 构建请求
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": full_prompt,
                    },
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{image_base64}",
                        },
                    },
                ],
            }
        ]
        
        url = f"{self.api_base}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": messages,
        }
        
        # 打印请求信息（不包含敏感的 API Key 和完整 base64 图片）
        logger.debug(f"AI 请求: url={url}, model={self.model}, timeout={self.timeout}s")
        logger.debug(f"AI 请求 prompt: {full_prompt[:500]}..." if len(full_prompt) > 500 else f"AI 请求 prompt: {full_prompt}")
        logger.debug(f"AI 请求图片大小: {len(image_data)} bytes")
        
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            
            result = response.json()
            content = result["choices"][0]["message"]["content"].strip()
            
            logger.info(f"图像识别结果: {content}")
            return content
    
    async def recognize_image_from_url(
        self,
        image_url: str,
        prompt: str,
        options: Optional[list[str]] = None,
    ) -> str:
        """
        从 URL 识别图片内容
        
        Args:
            image_url: 图片 URL
            prompt: 识别提示词
            options: 可选的选项列表
            
        Returns:
            识别结果文本
        """
        # 下载图片
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.get(image_url)
            response.raise_for_status()
            image_data = response.content
        
        return await self.recognize_image(image_data, prompt, options)
    
    async def recognize_captcha(
        self,
        image_data: bytes,
        button_options: list[str],
    ) -> Optional[str]:
        """
        识别验证码图片并选择正确的按钮
        
        专门用于 Emby 签到验证码识别。
        
        Args:
            image_data: 验证码图片数据
            button_options: 按钮选项列表
            
        Returns:
            应该点击的按钮文字，识别失败返回 None
        """
        prompt = """这是一个验证码图片，图片中显示了一个品牌、产品、公司、网站或物品的标识。
请识别图片中的内容属于什么类别。

例如：
- 如果图片是 YOUKU/优酷、B站、爱奇艺等，它是"视频网站"
- 如果图片是淘宝、京东、拼多多等，它是"购物网站"  
- 如果图片是路由器、电脑、手机等，它是对应的设备名称
- 如果图片是外星人、动物等，它是对应的名称"""
        
        try:
            result = await self.recognize_image(image_data, prompt, button_options)
            
            # 检查结果是否在选项中
            for option in button_options:
                if option in result or result in option:
                    return option
            
            # 如果完全匹配失败，返回原始结果让调用者处理
            logger.warning(f"识别结果 '{result}' 不在选项中: {button_options}")
            return result
            
        except Exception as e:
            logger.error(f"验证码识别失败: {e}")
            return None
