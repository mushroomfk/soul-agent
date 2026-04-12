"""
蒸馏管线共享 LLM 调用工具（带 fallback chain）。

所有蒸馏阶段（atomize / synthesize / score）统一走这里，
避免每个模块各自管理 client / fallback / json repair 逻辑。
fallback chain 取 json_fallback_chain[:2]（最多 3 个模型），
避免长链路拖慢整体速度。
"""

from __future__ import annotations

import os
from typing import Any

from src.utils.logger import logger

# 默认开启，设置 OWNER_BOOTSTRAP_USE_LLM=false 可降级
USE_LLM = os.getenv("OWNER_BOOTSTRAP_USE_LLM", "true").lower() not in {"0", "false", "no"}

# fallback chain 最多额外尝试几个模型
_MAX_FALLBACK = 2


async def call_json_llm(
    system_prompt: str,
    user_content: str,
    *,
    max_tokens: int = 1200,
    temperature: float = 0.2,
    content_limit: int = 4000,
) -> Any | None:
    """
    调用 LLM 提取 JSON，自动走 fallback chain。

    返回解析后的 dict/list；全部失败返回 None。
    """
    if not USE_LLM:
        return None
    from src.config import get_async_llm_client, llm_config
    from src.utils.json_repair import extract_json_from_llm

    models = [llm_config.json_model] + llm_config.json_fallback_chain[:_MAX_FALLBACK]
    truncated = user_content[:content_limit]

    for model in models:
        try:
            client = get_async_llm_client(model)
            resp = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": truncated},
                ],
                max_tokens=max_tokens,
                temperature=temperature,
            )
            raw = (resp.choices[0].message.content or "").strip()
            parsed = extract_json_from_llm(raw)
            if parsed is not None:
                return parsed
            logger.debug("蒸馏 LLM JSON 解析失败（%s），尝试下一个", model)
        except Exception as e:
            logger.debug("蒸馏 LLM 调用失败（%s）: %s", model, e)

    return None


async def call_text_llm(
    system_prompt: str,
    user_content: str,
    *,
    max_tokens: int = 600,
    temperature: float = 0.3,
    content_limit: int = 4000,
) -> str | None:
    """
    调用 LLM 获取文本回复，自动走 fallback chain。

    返回非空字符串；全部失败返回 None。
    """
    if not USE_LLM:
        return None
    from src.config import get_async_llm_client, llm_config

    models = [llm_config.json_model] + llm_config.json_fallback_chain[:_MAX_FALLBACK]
    truncated = user_content[:content_limit]

    for model in models:
        try:
            client = get_async_llm_client(model)
            resp = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": truncated},
                ],
                max_tokens=max_tokens,
                temperature=temperature,
            )
            text = (resp.choices[0].message.content or "").strip()
            if text:
                return text
        except Exception as e:
            logger.debug("蒸馏 LLM 文本调用失败（%s）: %s", model, e)

    return None
