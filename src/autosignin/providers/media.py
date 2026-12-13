"""
媒体与图像预处理模块

提供：
1. 基于文件头魔数的图片 MIME 自动检测（避免将 JPEG 误标为 PNG）；
2. 动画验证码（GIF / MP4）多帧提取与帧一致性掩码暗化合成，
   可有效过滤动态随机干扰元素并还原闪烁文字，供任意动态验证码服务复用。
"""
import io
import logging
import os
import tempfile
from typing import Optional

logger = logging.getLogger(__name__)


def detect_image_mime(image_data: bytes) -> str:
    """
    根据二进制魔数检测图片真实 MIME 类型

    Args:
        image_data: 图片原始字节流

    Returns:
        MIME 类型字符串（默认回退为 image/png）
    """
    if image_data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image_data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image_data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(image_data) >= 12 and image_data[:4] == b"RIFF" and image_data[8:12] == b"WEBP":
        return "image/webp"
    if image_data.startswith(b"BM"):
        return "image/bmp"
    return "image/png"


def _frame_to_rgb_array(frame_array, base_size: tuple[int, int]):
    """将单帧数组统一转换为指定尺寸的 RGB uint8 numpy 数组"""
    import numpy as np
    from PIL import Image

    if frame_array.ndim == 2:
        frame_img = Image.fromarray(frame_array, mode="L").convert("RGB")
    elif frame_array.shape[2] == 4:
        frame_img = Image.fromarray(frame_array, mode="RGBA").convert("RGB")
    else:
        frame_img = Image.fromarray(frame_array[..., :3], mode="RGB")

    if frame_img.size != base_size:
        frame_img = frame_img.resize(base_size)

    return np.asarray(frame_img, dtype=np.uint8)


def synthesize_animation_frames(
    media_data: bytes,
    *,
    white_threshold: int = 245,
    min_frame_divisor: int = 4,
) -> Optional[bytes]:
    """
    对闪烁动画验证码（GIF / MP4）进行多帧提取与稳定掩码暗化合成

    原理：
    - 随机移动的干扰圆点/线条在同一像素位置出现次数极少；
    - 验证码文字笔画会在多帧的相同位置反复出现；
    - 仅允许非白出现频次达到阈值的“稳定像素”参与取较暗合成，输出干净的静态 PNG。

    Args:
        media_data: 动画文件二进制内容（GIF 或 MP4）
        white_threshold: 判定“非白像素”的灰度上限（默认 245）
        min_frame_divisor: 稳定帧数比例分母（默认 4，即至少在 1/4 的帧中出现）

    Returns:
        合成后的 PNG 图片字节流；处理失败返回 None
    """
    if not media_data:
        return None

    try:
        import imageio.v3 as iio
        import numpy as np
        from PIL import Image
    except ImportError as exc:
        logger.error("动画预处理缺少依赖（请安装 imageio、imageio-ffmpeg、Pillow、numpy）: %s", exc)
        return None

    suffix = ".gif" if media_data.startswith((b"GIF87a", b"GIF89a")) else ".mp4"
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp_file:
            tmp_file.write(media_data)
            tmp_path = tmp_file.name

        frames = []
        try:
            for frame in iio.imiter(tmp_path):
                frames.append(frame)
        except Exception:
            frame = iio.imread(tmp_path)
            if frame.ndim == 4:
                frames = list(frame)
            else:
                frames.append(frame)

        if not frames:
            logger.warning("动画未解析出任何有效帧")
            return None

        h, w = int(frames[0].shape[0]), int(frames[0].shape[1])
        base_size = (w, h)
        rgb_frames = [_frame_to_rgb_array(frame, base_size) for frame in frames]
        total_frames = len(rgb_frames)
        logger.debug("动画解析完成，共 %d 帧，尺寸 %dx%d", total_frames, w, h)

        # 统计每个像素在所有帧中“非白”的出现次数
        count = np.zeros((h, w), dtype=np.uint16)
        for rgb in rgb_frames:
            gray = rgb.astype(np.float32).mean(axis=2)
            count += (gray < white_threshold).astype(np.uint16)

        if total_frames <= 2:
            min_frames = 1
        else:
            min_frames = min(total_frames, max(2, total_frames // max(1, min_frame_divisor)))

        stable_mask = count >= min_frames
        logger.debug(
            "帧稳定掩码计算完成: 阈值 >= %d/%d 帧，稳定像素占比 %.3f",
            min_frames,
            total_frames,
            float(stable_mask.mean()),
        )

        # 白底画布上，仅在稳定掩码区域内保留更暗像素
        composite = np.full((h, w, 3), 255, dtype=np.uint8)
        composite_brightness = np.full((h, w), 255.0, dtype=np.float32)

        for rgb in rgb_frames:
            brightness = rgb.astype(np.float32).mean(axis=2)
            update_mask = (brightness < composite_brightness) & stable_mask
            composite[update_mask] = rgb[update_mask]
            composite_brightness[update_mask] = brightness[update_mask]

        output = io.BytesIO()
        Image.fromarray(composite, mode="RGB").save(output, format="PNG")
        return output.getvalue()
    except Exception as exc:
        logger.error("动画帧合成失败: %s", exc)
        return None
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError as exc:
                logger.debug("清理临时动画文件失败 (%s): %s", tmp_path, exc)
