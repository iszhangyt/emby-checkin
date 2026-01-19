"""
探花 Emby 签到处理器

签到流程：
1. 发送 /start 命令调出面板
2. 点击"个人信息"按钮
3. 点击"签到"按钮
4. 机器人发送验证码 GIF 图片，同时消息变为验证码选择界面
5. AI 识别验证码后点击正确的按钮
6. 签到成功或失败
"""
import asyncio
import io
import logging
import re
from typing import Optional

from pyrogram.types import Message
from pyrogram.errors import BadRequest

from ..base_handler import BaseSigninHandler
from ..registry import register_handler
from ..result import SigninResult, SigninStatus
from ..image_recognizer import ImageRecognizer


logger = logging.getLogger(__name__)


@register_handler("tanhua")
class TanhuaHandler(BaseSigninHandler):
    """
    探花 Emby 签到处理器
    
    机器人: @TanhuaTvBot
    命令: /start
    验证方式: GIF 验证码 + 按钮选择
    """
    
    SIGNIN_COMMAND = "/start"
    PERSONAL_INFO_BUTTON = "个人信息"
    SIGNIN_BUTTON_TEXT = "签到"
    
    # 已知的关键词模式
    SUCCESS_PATTERNS = [
        r"签到获得积分",
        r"获得积分[：:]\s*(\d+)",
    ]
    
    ALREADY_SIGNED_PATTERNS = [
        r"已经签到",
        r"今[日天]已签",
        r"今日已签到",  # 重复签到时显示
    ]
    
    FAILED_PATTERNS = [
        r"验证码错误",
        r"签到失败",
    ]
    
    # 服务器异常模式
    SERVER_ERROR_PATTERNS = [
        r"服务器异常",
        r"emby 服务器异常",
        r"群内看看消息",
    ]
    
    async def signin(self) -> SigninResult:
        """执行签到流程"""
        
        # 获取 AI 识别器配置
        ai_config = self.server_config.extra.get("ai", {})
        api_key = ai_config.get("api_key", "")
        api_base = ai_config.get("api_base", "https://api.openai.com/v1")
        model = ai_config.get("model", "gpt-4o-mini")
        
        if not api_key:
            return self.error("未配置 AI API Key，无法识别验证码")
        
        # 创建图像识别器
        recognizer = ImageRecognizer(
            api_key=api_key,
            api_base=api_base,
            model=model,
        )
        
        try:
            # 1. 发送命令调出面板
            self.logger.info(f"发送命令: {self.SIGNIN_COMMAND}")
            await self.send_command(self.SIGNIN_COMMAND)
            
            await asyncio.sleep(2)
            
            # 获取面板消息
            panel_msg = await self._get_latest_bot_message()
            if not panel_msg:
                return self.error("未找到面板消息")
            
            # 检查服务器是否异常
            panel_text = panel_msg.text or panel_msg.caption or ""
            if self._check_server_error(panel_text):
                return self.error("服务器异常，无法签到")
            
            # 2. 点击"个人信息"按钮
            personal_btn = self.find_button_by_text(
                panel_msg, 
                self.PERSONAL_INFO_BUTTON, 
                partial_match=True
            )
            
            if personal_btn:
                self.logger.info(f"点击按钮: {personal_btn.text}")
                old_text = panel_msg.text or panel_msg.caption or ""
                await self.client.click_inline_button(
                    self.bot_username,
                    panel_msg.id,
                    personal_btn.callback_data,
                    timeout=self.timeout,
                )
                
                # 轮询等待消息更新
                panel_msg = await self._wait_for_message_update(
                    panel_msg.id, 
                    old_text,
                    max_wait=10
                )
                if not panel_msg:
                    return self.error("获取更新后的消息失败")
            
            # 3. 点击"签到"按钮
            signin_btn = self.find_button_by_text(
                panel_msg,
                self.SIGNIN_BUTTON_TEXT,
                partial_match=True
            )
            
            if not signin_btn:
                # 检查是否已经在验证码界面或已签到
                text = panel_msg.text or panel_msg.caption or ""
                if self._check_success(text):
                    return self._parse_success(text)
                elif self._check_already_signed(text):
                    return self.already_signed(message=text)
                else:
                    return self.error(f"未找到签到按钮: {self.SIGNIN_BUTTON_TEXT}")
            
            self.logger.info(f"点击按钮: {signin_btn.text}")
            old_text = panel_msg.text or panel_msg.caption or ""
            await self.client.click_inline_button(
                self.bot_username,
                panel_msg.id,
                signin_btn.callback_data,
                timeout=self.timeout,
            )
            
            # 轮询等待消息更新
            updated_msg = await self._wait_for_message_update(
                panel_msg.id,
                old_text,
                max_wait=10
            )
            
            # 检查是否是"今日已签到"状态
            if updated_msg:
                text = updated_msg.text or updated_msg.caption or ""
                if self._check_already_signed(text):
                    return self.already_signed(message=text)
                if self._check_success(text):
                    return self._parse_success(text)
            
            # 验证码处理（支持重试）
            MAX_CAPTCHA_RETRIES = 3
            last_error = None
            
            for attempt in range(1, MAX_CAPTCHA_RETRIES + 1):
                if attempt > 1:
                    self.logger.info(f"验证码重试 ({attempt}/{MAX_CAPTCHA_RETRIES})...")
                    # 重新点击签到按钮
                    panel_msg = await self._get_message_by_id(panel_msg.id)
                    if not panel_msg:
                        return self.error("获取面板消息失败")
                    
                    signin_btn = self.find_button_by_text(
                        panel_msg,
                        self.SIGNIN_BUTTON_TEXT,
                        partial_match=True
                    )
                    
                    if not signin_btn:
                        # 可能需要先返回主菜单再进入个人信息
                        return_btn = self.find_button_by_text(panel_msg, "返回", partial_match=True)
                        if return_btn:
                            await self.client.click_inline_button(
                                self.bot_username, panel_msg.id, return_btn.callback_data
                            )
                            await asyncio.sleep(1)
                            # 重新进入签到流程
                            panel_msg = await self._get_message_by_id(panel_msg.id)
                            if panel_msg:
                                personal_btn = self.find_button_by_text(panel_msg, self.PERSONAL_INFO_BUTTON, partial_match=True)
                                if personal_btn:
                                    await self.client.click_inline_button(
                                        self.bot_username, panel_msg.id, personal_btn.callback_data
                                    )
                                    await asyncio.sleep(1)
                                    panel_msg = await self._get_message_by_id(panel_msg.id)
                                    if panel_msg:
                                        signin_btn = self.find_button_by_text(panel_msg, self.SIGNIN_BUTTON_TEXT, partial_match=True)
                        
                        if not signin_btn:
                            last_error = "无法找到签到按钮进行重试"
                            continue
                    
                    old_text = panel_msg.text or panel_msg.caption or ""
                    await self.client.click_inline_button(
                        self.bot_username,
                        panel_msg.id,
                        signin_btn.callback_data,
                        timeout=self.timeout,
                    )
                    await self._wait_for_message_update(panel_msg.id, old_text, max_wait=5)
                
                # 4. 获取验证码图片和验证码选择界面
                captcha_msg = await self._find_captcha_image()
                
                if not captcha_msg:
                    result_msg = await self._get_latest_bot_message()
                    if result_msg:
                        text = result_msg.text or result_msg.caption or ""
                        if self._check_success(text):
                            return self._parse_success(text)
                        elif self._check_already_signed(text):
                            return self.already_signed(message=text)
                    last_error = "未找到验证码图片"
                    continue
                
                # 获取验证码选择界面
                captcha_panel = await self._get_message_by_id(panel_msg.id)
                if not captcha_panel:
                    captcha_panel = await self._get_latest_bot_message()
                
                if not captcha_panel:
                    last_error = "未找到验证码选择界面"
                    continue
                
                # 获取验证码按钮选项
                buttons = self.get_all_buttons(captcha_panel)
                if not buttons:
                    last_error = "验证码选择界面没有按钮"
                    continue
                
                captcha_buttons = [
                    btn for btn in buttons 
                    if not any(kw in btn.text for kw in ["返回", "菜单", "取消"])
                ]
                
                if not captcha_buttons:
                    last_error = "未找到验证码按钮"
                    continue
                
                button_texts = [btn.text for btn in captcha_buttons]
                self.logger.info(f"验证码按钮选项: {button_texts}")
                
                # 验证码选项应该至少有 2 个（通常是 4 个）
                # 如果只有 1 个"签到"按钮，说明没有正确获取到验证码界面
                if len(captcha_buttons) < 2:
                    self.logger.warning(f"验证码选项数量异常: {len(captcha_buttons)}，可能未正确获取验证码界面")
                    # 检查是否是签到按钮
                    if any("签到" in btn.text for btn in captcha_buttons):
                        last_error = "验证码界面未正确加载，只有签到按钮"
                        continue
                
                # 5. 下载并识别验证码
                self.logger.info("正在下载验证码图片...")
                
                if captcha_msg.animation:
                    media = captcha_msg.animation
                elif captcha_msg.photo:
                    media = captcha_msg.photo
                elif captcha_msg.document:
                    media = captcha_msg.document
                else:
                    last_error = "验证码消息没有图片"
                    continue
                
                photo_data = await self.client.client.download_media(media, in_memory=True)
                if not photo_data:
                    last_error = "无法下载验证码图片"
                    continue
                
                photo_bytes = bytes(photo_data.getbuffer())
                
                # 处理动画
                if captcha_msg.animation or (captcha_msg.document and 
                    captcha_msg.document.mime_type == "image/gif"):
                    self.logger.info("检测到 GIF 验证码，正在提取并合成帧...")
                    photo_bytes = self._process_gif_frames(photo_bytes)
                    if not photo_bytes:
                        last_error = "GIF 帧处理失败"
                        continue
                
                self.logger.info("正在识别验证码...")
                correct_option = await self._recognize_captcha(
                    recognizer, 
                    photo_bytes, 
                    button_texts
                )
                
                if not correct_option:
                    last_error = "验证码识别失败"
                    continue
                
                self.logger.info(f"识别结果: {correct_option}")
                
                # 6. 点击对应按钮
                target_button = None
                for btn in captcha_buttons:
                    if btn.text.upper() == correct_option.upper():
                        target_button = btn
                        break
                    if correct_option.upper() in btn.text.upper() or btn.text.upper() in correct_option.upper():
                        target_button = btn
                        break
                
                if not target_button:
                    last_error = f"未找到匹配的按钮: {correct_option}"
                    continue
                
                self.logger.info(f"点击按钮: {target_button.text}")
                
                try:
                    await self.client.click_inline_button(
                        self.bot_username,
                        captcha_panel.id,
                        target_button.callback_data,
                        timeout=self.timeout,
                    )
                except BadRequest as e:
                    self.logger.debug(f"点击按钮异常: {e}")
                
                # 7. 等待签到结果
                await asyncio.sleep(2)
                
                result_msg = await self._get_message_by_id(captcha_panel.id)
                if not result_msg:
                    result_msg = await self._get_latest_bot_message()
                
                if result_msg:
                    text = result_msg.text or result_msg.caption or ""
                    
                    if self._check_success(text):
                        return self._parse_success(text)
                    elif self._check_failed(text):
                        # 验证码错误，继续重试
                        self.logger.warning(f"验证码错误，尝试 {attempt}/{MAX_CAPTCHA_RETRIES}")
                        last_error = "验证码错误"
                        continue
                    elif self._check_already_signed(text):
                        return self.already_signed(message=text)
                    elif self._check_server_error(text):
                        return self.error("服务器异常，无法签到")
                    else:
                        # 没有明确匹配任何模式，记录警告并继续
                        # 注意：不能简单地看到"积分"就返回成功，因为个人信息页也有积分
                        self.logger.warning(f"无法识别签到结果: {text[:100]}...")
                        last_error = f"无法识别签到结果"
                        continue
            
            # 所有重试都失败
            return self.failed(message=f"验证码识别失败，已重试 {MAX_CAPTCHA_RETRIES} 次", error=last_error)
                
        except Exception as e:
            self.logger.exception("签到过程发生异常")
            return self.error(str(e))
    
    async def _recognize_captcha(
        self, 
        recognizer: ImageRecognizer, 
        image_data: bytes, 
        options: list[str]
    ) -> Optional[str]:
        """识别验证码并匹配选项"""
        
        prompt = """这是一个验证码图片，请识别图片中显示的字母和数字。
验证码通常是 4-5 个字符的组合，可能包含大小写字母和数字。
请只返回验证码的文本内容，不要有其他任何文字。"""
        
        try:
            result = await recognizer.recognize_image(image_data, prompt, options)
            
            # 清理结果（去除空格和特殊字符）
            result = re.sub(r'[^a-zA-Z0-9]', '', result).upper()
            
            # 在选项中查找最匹配的
            for option in options:
                clean_option = re.sub(r'[^a-zA-Z0-9]', '', option).upper()
                if clean_option == result:
                    return option
                # 部分匹配
                if result in clean_option or clean_option in result:
                    return option
            
            # 如果没有完全匹配，返回识别结果
            self.logger.warning(f"识别结果 '{result}' 不在选项中: {options}")
            return result
            
        except Exception as e:
            self.logger.error(f"验证码识别失败: {e}")
            return None
    
    async def _get_latest_bot_message(self) -> Optional[Message]:
        """获取机器人的最新消息"""
        try:
            async for msg in self.client.client.get_chat_history(
                self.bot_username, limit=5
            ):
                if msg.from_user and msg.from_user.is_bot:
                    return msg
            return None
        except Exception as e:
            self.logger.error(f"获取消息失败: {e}")
            return None
    
    async def _get_message_by_id(self, message_id: int) -> Optional[Message]:
        """通过 ID 获取消息"""
        try:
            return await self.client.get_message(self.bot_username, message_id)
        except Exception as e:
            self.logger.error(f"获取消息 {message_id} 失败: {e}")
            return None
    
    async def _wait_for_message_update(
        self, 
        message_id: int, 
        old_text: str,
        max_wait: int = 10,
        check_interval: float = 0.5
    ) -> Optional[Message]:
        """
        轮询等待消息更新
        
        通过比较消息内容来检测消息是否已更新，解决网络延迟问题。
        
        Args:
            message_id: 要检查的消息 ID
            old_text: 更新前的消息文本
            max_wait: 最大等待时间（秒）
            check_interval: 检查间隔（秒）
            
        Returns:
            更新后的消息，如果超时则返回最后获取的消息
        """
        start_time = asyncio.get_event_loop().time()
        last_msg = None
        
        while True:
            elapsed = asyncio.get_event_loop().time() - start_time
            if elapsed >= max_wait:
                self.logger.debug(f"等待消息更新超时 ({max_wait}s)")
                break
            
            try:
                msg = await self._get_message_by_id(message_id)
                if msg:
                    last_msg = msg
                    new_text = msg.text or msg.caption or ""
                    
                    # 如果文本变化了，说明消息已更新
                    if new_text != old_text:
                        self.logger.debug(f"消息已更新 (耗时 {elapsed:.1f}s)")
                        return msg
            except Exception as e:
                self.logger.debug(f"获取消息时出错: {e}")
            
            await asyncio.sleep(check_interval)
        
        # 超时后返回最后获取的消息
        return last_msg
    
    async def _find_captcha_image(self) -> Optional[Message]:
        """查找验证码图片消息"""
        try:
            async for msg in self.client.client.get_chat_history(
                self.bot_username, limit=10
            ):
                if msg.from_user and msg.from_user.is_bot:
                    # 验证码通常是 GIF 动画或图片
                    if msg.animation or msg.photo or msg.document:
                        return msg
            return None
        except Exception as e:
            self.logger.error(f"查找验证码图片失败: {e}")
            return None
    
    def _check_success(self, text: str) -> bool:
        """检查是否签到成功"""
        for pattern in self.SUCCESS_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _check_already_signed(self, text: str) -> bool:
        """检查是否已签到"""
        for pattern in self.ALREADY_SIGNED_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _check_failed(self, text: str) -> bool:
        """检查是否签到失败"""
        for pattern in self.FAILED_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _check_server_error(self, text: str) -> bool:
        """检查是否服务器异常"""
        for pattern in self.SERVER_ERROR_PATTERNS:
            if re.search(pattern, text):
                return True
        return False
    
    def _parse_success(self, text: str) -> SigninResult:
        """解析成功消息"""
        earned = None
        total = None
        
        # "签到获得积分: 5" -> 获得 5 积分
        match = re.search(r"获得积分[：:]\s*(\d+)", text)
        if match:
            earned = int(match.group(1))
        
        # "当前积分: 610" -> 总共 610 积分
        match = re.search(r"当前积分[：:]\s*(\d+)", text)
        if match:
            total = int(match.group(1))
        
        return self.success(
            message=text,
            points_earned=earned,
            total_points=total,
        )
    
    def _process_gif_frames(self, media_data: bytes) -> Optional[bytes]:
        """
        处理动画验证码：提取所有帧并叠加合成
        
        由于验证码是闪烁动画，每帧只显示部分字母，
        通过叠加所有帧可以获得完整的验证码图像。
        
        支持 GIF 和 MP4 格式（Telegram 会将 GIF 转换为 MP4）。
        
        Args:
            media_data: 动画文件的二进制数据
            
        Returns:
            合成后的 PNG 图片二进制数据
        """
        import tempfile
        import os
        
        try:
            import imageio.v3 as iio
            from PIL import Image
            import numpy as np
            
            # 将数据写入临时文件（imageio 需要文件路径来处理视频）
            with tempfile.NamedTemporaryFile(delete=False, suffix='.mp4') as tmp_file:
                tmp_file.write(media_data)
                tmp_path = tmp_file.name
            
            try:
                # 读取所有帧
                frames = []
                try:
                    # 尝试作为视频读取
                    for frame in iio.imiter(tmp_path):
                        frames.append(frame)
                except Exception:
                    # 尝试作为图片读取（单帧 GIF）
                    frame = iio.imread(tmp_path)
                    frames.append(frame)
                
                if not frames:
                    self.logger.warning("动画没有帧")
                    return None
                
                self.logger.info(f"动画共有 {len(frames)} 帧")
                
                # === 新增：帧一致性掩码（稳定出现的像素才允许进入合成）===
                # 思路：干扰圈每帧位置变化大，某个像素“变暗/非白”的次数很少
                #      文字笔画在多个帧里会反复出现在相同位置，因此计数更高
                h, w = frames[0].shape[0], frames[0].shape[1]
                count = np.zeros((h, w), dtype=np.uint16)

                for frame_array in frames:
                    # 转灰度用来判断“非白”
                    if frame_array.ndim == 2:
                        gray = frame_array.astype(np.float32)
                    else:
                        rgb = frame_array[..., :3].astype(np.float32)
                        gray = rgb.mean(axis=2)

                    # 认为“不是纯白背景”的像素（阈值别太严，245 对浅字也友好一些）
                    non_white = gray < 245
                    count += non_white.astype(np.uint16)

                # 至少在这些帧里出现过才算“稳定”
                # len//4 通常效果不错；如果你发现字缺失，把分母调大一点（比如 //5）
                min_frames = max(3, len(frames) // 4)
                stable_mask = count >= min_frames

                self.logger.info(f"稳定像素阈值: >= {min_frames} 帧（稳定像素占比约 {stable_mask.mean():.3f}）")

                # === 原逻辑：合成 ===
                base_size = (w, h)  # (width, height)
                composite = Image.new('RGB', base_size, (255, 255, 255))
                
                for i, frame_array in enumerate(frames):
                    # 转换为 PIL Image
                    if len(frame_array.shape) == 2:
                        # 灰度图
                        frame_img = Image.fromarray(frame_array, mode='L').convert('RGB')
                    elif frame_array.shape[2] == 4:
                        # RGBA
                        frame_img = Image.fromarray(frame_array, mode='RGBA').convert('RGB')
                    else:
                        # RGB
                        frame_img = Image.fromarray(frame_array, mode='RGB')
                    
                    # 确保尺寸一致
                    if frame_img.size != base_size:
                        frame_img = frame_img.resize(base_size)
                    
                    # ✅ 替换为“带掩码”的暗化混合：只有 stable_mask 为 True 的像素才会参与更新
                    composite = self._blend_darker_rgb_masked(composite, frame_img, stable_mask)
                
                # 转换为 PNG 格式输出
                output = io.BytesIO()
                composite.save(output, format='PNG')
                output.seek(0)
                
                self.logger.info("动画帧合成完成")
                return output.read()
                
            finally:
                # 删除临时文件
                try:
                    os.unlink(tmp_path)
                except:
                    pass
            
        except ImportError as e:
            self.logger.error(f"需要安装依赖库: pip install imageio imageio-ffmpeg Pillow，错误: {e}")
            return None
        except Exception as e:
            self.logger.error(f"动画处理失败: {e}")
            return None
    
    # === 新增：带“稳定掩码”的 darker 合成（最关键改动）===
    def _blend_darker_rgb_masked(self, img1: 'Image.Image', img2: 'Image.Image', mask2d) -> 'Image.Image':
        """
        混合两张 RGB 图片：只在 mask2d=True 的位置参与“取较暗”更新
        """
        from PIL import Image
        import numpy as np

        arr1 = np.array(img1)
        arr2 = np.array(img2)

        brightness1 = arr1.mean(axis=2)
        brightness2 = arr2.mean(axis=2)

        # img2 更暗的像素位置
        darker = brightness2 < brightness1

        # 只允许稳定像素参与更新
        use_arr2 = darker & mask2d

        out = arr1.copy()
        out[use_arr2] = arr2[use_arr2]
        return Image.fromarray(out.astype(np.uint8))

