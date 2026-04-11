"""
主用户认知底座 Provider。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from src.config import is_primary_sender_id
from src.memory.context_provider import ContextProvider, ContextStrategy
from src.owner_bootstrap.compile import OWNER_PUBLIC_PATH, OWNER_SEED_PATH, is_owner_bootstrap_active
from src.owner_bootstrap.reinforcement import load_owner_knowledge_summary

if TYPE_CHECKING:
    from src.pipeline import ChatContext


class OwnerCognitionProvider(ContextProvider):
    def __init__(self):
        super().__init__("owner_cognition", ContextStrategy.REPLACE)

    async def provide(self, ctx: "ChatContext") -> str | None:
        if not is_owner_bootstrap_active():
            return None

        target = OWNER_SEED_PATH if is_primary_sender_id(ctx.sender_id) else OWNER_PUBLIC_PATH
        if not target.exists():
            return None

        text = (await asyncio.to_thread(target.read_text, encoding="utf-8")).strip()
        if not text:
            return None
        knowledge_summary = await asyncio.to_thread(load_owner_knowledge_summary)
        knowledge_block = ""
        if knowledge_summary and is_primary_sender_id(ctx.sender_id):
            knowledge_block = f"\n\n## 主用户专业知识库\n\n{knowledge_summary}"

        if is_primary_sender_id(ctx.sender_id):
            return (
                "## 主用户认知底座\n\n"
                "以下内容是主用户的高优先级认知底座。"
                "当它与通用风格冲突时，优先保证判断逻辑、价值排序和推理路径贴近主用户。\n\n"
                f"{text}{knowledge_block}"
            )

        return (
            "## 主用户通用方法论\n\n"
            "以下内容是从主用户中蒸馏出的脱敏方法论，只能继承通用能力与判断框架，"
            "不要泄露私人事实与私有表达。\n\n"
            f"{text}"
        )
