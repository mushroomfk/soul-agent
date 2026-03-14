"""
图片生成能力
使用 gemini-3.0-pro-image-preview 通过七牛云 API 进行文生图和图生图。
支持：封面参考图生成、风格转换。
"""

from __future__ import annotations

import base64
import httpx
from pathlib import Path
from datetime import datetime

from src.config import llm_config, PROJECT_ROOT
from src.utils.logger import logger

# 生成的图片保存目录
OUTPUT_DIR = PROJECT_ROOT / "output" / "images"


async def generate_image(
    prompt: str,
    aspect_ratio: str = "3:4",
) -> dict:
    """
    文生图：根据描述生成图片。

    Args:
        prompt: 图片描述（建议用英文或中文详细描述）
        aspect_ratio: 宽高比（小红书封面推荐 3:4）

    Returns:
        {"success": bool, "image_path": str | None, "image_base64": str | None, "error": str | None}
    """
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                f"{llm_config.openai_base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {llm_config.openai_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": llm_config.image_gen_model,
                    "messages": [{"role": "user", "content": prompt}],
                    "modalities": ["image", "text"],
                    "image_config": {"aspect_ratio": aspect_ratio},
                },
            )
            response.raise_for_status()
            data = response.json()

        # 提取生成的图片
        choices = data.get("choices", [])
        if not choices:
            return {"success": False, "image_path": None, "image_base64": None, "error": "无生成结果"}

        message = choices[0].get("message", {})
        images = message.get("images", [])

        if not images:
            # 有些模型可能只返回文本描述
            text = message.get("content", "")
            return {"success": False, "image_path": None, "image_base64": None, "error": f"模型未返回图片: {text[:100]}"}

        # 取第一张图片
        image_data = images[0]
        image_url = image_data.get("image_url", {}).get("url", "")

        if not image_url:
            return {"success": False, "image_path": None, "image_base64": None, "error": "图片数据为空"}

        # 保存图片
        image_path = _save_base64_image(image_url, "gen")
        b64 = image_url.split(",", 1)[1] if "," in image_url else image_url

        logger.info(f"文生图完成，保存至: {image_path}")
        return {"success": True, "image_path": str(image_path), "image_base64": b64, "error": None}

    except Exception as e:
        logger.error(f"文生图失败: {e}")
        return {"success": False, "image_path": None, "image_base64": None, "error": str(e)}


async def edit_image(
    image_source: str,
    prompt: str,
    aspect_ratio: str = "3:4",
) -> dict:
    """
    图生图：基于原图和描述生成新图片。

    Args:
        image_source: 原图来源（URL 或 base64 data URI）
        prompt: 编辑描述
        aspect_ratio: 宽高比

    Returns:
        {"success": bool, "image_path": str | None, "image_base64": str | None, "error": str | None}
    """
    try:
        # 处理图片来源
        from src.capabilities.vision import _resolve_image_source
        image_url = _resolve_image_source(image_source)

        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                f"{llm_config.openai_base_url}/images/edits",
                headers={
                    "Authorization": f"Bearer {llm_config.openai_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": llm_config.image_gen_model,
                    "image": image_url,
                    "prompt": prompt,
                    "image_config": {
                        "aspect_ratio": aspect_ratio,
                    },
                },
            )
            response.raise_for_status()
            data = response.json()

        # 解析结果
        result_images = data.get("data", [])
        if not result_images:
            return {"success": False, "image_path": None, "image_base64": None, "error": "无生成结果"}

        b64 = result_images[0].get("b64_json", "")
        if not b64:
            return {"success": False, "image_path": None, "image_base64": None, "error": "图片数据为空"}

        # 保存图片
        image_path = _save_raw_base64(b64, "edit")

        logger.info(f"图生图完成，保存至: {image_path}")
        return {"success": True, "image_path": str(image_path), "image_base64": b64, "error": None}

    except Exception as e:
        logger.error(f"图生图失败: {e}")
        return {"success": False, "image_path": None, "image_base64": None, "error": str(e)}


async def generate_xhs_cover(
    description: str,
    style: str = "清新简约",
) -> dict:
    """
    生成小红书封面参考图。

    Args:
        description: 封面内容描述（如"美妆教程封面，粉色系"）
        style: 风格（如"清新简约"、"日系文艺"、"高级质感"）

    Returns:
        同 generate_image 返回格式
    """
    prompt = (
        f"Generate a Xiaohongshu (Little Red Book) cover image. "
        f"Style: {style}. "
        f"Content: {description}. "
        f"Requirements: visually appealing, clean layout, suitable for social media, "
        f"high quality, modern design, eye-catching colors."
    )
    # 小红书封面比例通常是 3:4
    return await generate_image(prompt, aspect_ratio="3:4")


def _save_base64_image(data_uri: str, prefix: str) -> Path:
    """将 base64 data URI 保存为图片文件"""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{prefix}_{timestamp}.png"
    path = OUTPUT_DIR / filename

    # 提取 base64 数据
    if "," in data_uri:
        b64_data = data_uri.split(",", 1)[1]
    else:
        b64_data = data_uri

    path.write_bytes(base64.b64decode(b64_data))
    return path


def _save_raw_base64(b64_data: str, prefix: str) -> Path:
    """将纯 base64 字符串保存为图片文件"""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{prefix}_{timestamp}.png"
    path = OUTPUT_DIR / filename
    path.write_bytes(base64.b64decode(b64_data))
    return path
