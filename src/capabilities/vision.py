"""
多模态分析能力
- 图片分析：使用 qwen2.5-vl-72b-instruct，支持封面图分析、截图识别、数据面板读取。
- 视频理解：使用 doubao-seed-2.0-pro，支持视频内容描述、竞品分析、选题灵感提取。
"""

from __future__ import annotations

import base64
from pathlib import Path

from src.config import llm_config
from src.utils.logger import logger


async def analyze_image(
    image_source: str,
    question: str = "请详细描述这张图片的内容。",
) -> str:
    """
    分析图片内容。

    Args:
        image_source: 图片来源，支持以下格式：
            - URL（https://...）
            - base64 数据（data:image/...;base64,...）
            - 本地文件路径
        question: 针对图片的提问

    Returns:
        分析结果文本
    """
    try:
        from src.config import get_async_llm_client
        client = get_async_llm_client(llm_config.vision_model)

        # 构建 image_url
        image_url = _resolve_image_source(image_source)

        response = await client.chat.completions.create(
            model=llm_config.vision_model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": image_url}},
                    ],
                }
            ],
            max_tokens=2000,
        )

        result = response.choices[0].message.content or ""
        logger.info(f"图片分析完成，结果长度: {len(result)}")
        return result

    except Exception as e:
        logger.error(f"图片分析失败: {e}")
        return f"图片分析出错了: {e}"


async def analyze_xhs_cover(image_source: str) -> str:
    """分析小红书封面图，给出专业运营建议"""
    question = (
        "你是一位资深小红书运营专家，请分析这张小红书封面图：\n"
        "1. 整体视觉吸引力（1-10分）\n"
        "2. 构图分析（排版、色彩、文字位置）\n"
        "3. 目标受众判断\n"
        "4. 亮点和不足\n"
        "5. 具体改进建议（2-3条可执行的）\n\n"
        "请用专业但易懂的语言回答。"
    )
    return await analyze_image(image_source, question)


async def analyze_xhs_data(image_source: str) -> str:
    """分析小红书数据截图（创作者后台等）"""
    question = (
        "这是一张小红书数据截图（可能是创作者后台、笔记数据等）。\n"
        "请帮我：\n"
        "1. 识别并列出所有关键数据指标及其数值\n"
        "2. 分析数据表现（好的方面和需要改进的方面）\n"
        "3. 给出 2-3 条基于数据的运营建议\n\n"
        "如果看不清某些数字，请标注[模糊]。"
    )
    return await analyze_image(image_source, question)


# ──────────────────────────────────────────────
# 视频分析
# ──────────────────────────────────────────────

_VIDEO_MAX_SIZE = 10 * 1024 * 1024  # 10MB，与 feishu.py 下载限制对齐


async def analyze_video(
    video_source: str,
    question: str = "请详细描述这个视频的内容。",
) -> str:
    """
    分析视频内容。

    Args:
        video_source: 视频来源，支持以下格式：
            - URL（https://...）
            - base64 数据（data:video/...;base64,...）
            - 本地文件路径
        question: 针对视频的提问

    Returns:
        分析结果文本
    """
    try:
        from src.config import get_async_llm_client
        client = get_async_llm_client(llm_config.video_model)

        video_url = _resolve_video_source(video_source)

        response = await client.chat.completions.create(
            model=llm_config.video_model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {"type": "video_url", "video_url": {"url": video_url}},
                    ],
                }
            ],
            max_tokens=4000,
        )

        result = response.choices[0].message.content or ""
        logger.info(f"视频分析完成，结果长度: {len(result)}")
        return result

    except Exception as e:
        logger.error(f"视频分析失败: {e}")
        return f"视频分析出错了: {e}"


def _resolve_video_source(source: str) -> str:
    """
    统一处理视频来源，返回 API 可用的 URL。
    支持：URL / base64 data URI / 本地文件路径
    """
    if source.startswith(("http://", "https://")):
        return source

    if source.startswith("data:"):
        return source

    path = Path(source)
    if path.exists() and path.is_file():
        if path.stat().st_size > _VIDEO_MAX_SIZE:
            raise ValueError(
                f"视频文件过大（{path.stat().st_size / 1024 / 1024:.1f}MB），"
                f"限制 {_VIDEO_MAX_SIZE / 1024 / 1024:.0f}MB"
            )
        suffix = path.suffix.lower()
        mime_map = {
            ".mp4": "video/mp4",
            ".mov": "video/quicktime",
            ".avi": "video/x-msvideo",
            ".webm": "video/webm",
            ".mkv": "video/x-matroska",
        }
        mime = mime_map.get(suffix, "video/mp4")
        data = base64.b64encode(path.read_bytes()).decode("utf-8")
        return f"data:{mime};base64,{data}"

    logger.warning(f"无法识别视频来源格式，按 URL 处理: {source[:50]}...")
    return source


# ──────────────────────────────────────────────
# 图片来源解析
# ──────────────────────────────────────────────


def _resolve_image_source(source: str) -> str:
    """
    统一处理图片来源，返回 API 可用的 URL。
    支持：URL / base64 data URI / 本地文件路径
    """
    # 已经是 URL
    if source.startswith(("http://", "https://")):
        return source

    # 已经是 base64 data URI
    if source.startswith("data:"):
        return source

    # 本地文件路径 → 转 base64 data URI
    path = Path(source)
    if path.exists() and path.is_file():
        suffix = path.suffix.lower()
        mime_map = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".bmp": "image/bmp",
            ".gif": "image/gif",
            ".webp": "image/webp",
        }
        mime = mime_map.get(suffix, "image/jpeg")
        data = base64.b64encode(path.read_bytes()).decode("utf-8")
        return f"data:{mime};base64,{data}"

    # 兜底：假设是 URL
    logger.warning(f"无法识别图片来源格式，按 URL 处理: {source[:50]}...")
    return source
