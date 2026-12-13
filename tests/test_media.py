"""图片 MIME 自动检测与动态验证码帧稳定性合成单元测试。"""
import io

import numpy as np
from PIL import Image

from autosignin.providers.media import detect_image_mime, synthesize_animation_frames


def test_detect_image_mime_types() -> None:
    assert detect_image_mime(b"\x89PNG\r\n\x1a\nxxxx") == "image/png"
    assert detect_image_mime(b"\xff\xd8\xff\xe0xxxx") == "image/jpeg"
    assert detect_image_mime(b"GIF89axxxx") == "image/gif"
    assert detect_image_mime(b"RIFF\x00\x00\x00\x00WEBPxxxx") == "image/webp"
    assert detect_image_mime(b"BMxxxx") == "image/bmp"
    assert detect_image_mime(b"unknown") == "image/png"


def test_synthesize_animation_frames_keeps_stable_text_and_filters_noise() -> None:
    """
    构造 8 帧白底 GIF：
    - 区域 (10:20, 10:20) 在全部 8 帧中都是深黑色（模拟验证码稳定笔画）；
    - 每帧在不同独立坐标画一个灰色干扰点（每位置仅出现 1 次）。
    合成后稳定文字区域应保持深黑，随机干扰区域应被掩码过滤回纯白。
    """
    frames: list[Image.Image] = []
    for idx in range(8):
        arr = np.full((40, 40, 3), 255, dtype=np.uint8)
        # 稳定笔画区域
        arr[10:20, 10:20] = (15, 15, 15)
        # 每帧不同位置的随机干扰块
        noise_x = 2 + idx * 4
        arr[30:34, noise_x : noise_x + 3] = (80, 80, 80)
        frames.append(Image.fromarray(arr, mode="RGB"))

    gif_buffer = io.BytesIO()
    frames[0].save(
        gif_buffer,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
    )

    synthesized = synthesize_animation_frames(gif_buffer.getvalue())
    assert synthesized is not None
    assert detect_image_mime(synthesized) == "image/png"

    out_arr = np.asarray(Image.open(io.BytesIO(synthesized)).convert("RGB"))
    # 稳定区域应被暗化保留
    assert out_arr[15, 15].mean() < 30
    # 仅出现 1 帧的干扰点应被过滤掉，维持纯白
    assert out_arr[32, 3].mean() > 250


def test_synthesize_animation_frames_handles_empty_input() -> None:
    assert synthesize_animation_frames(b"") is None
