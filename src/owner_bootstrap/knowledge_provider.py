"""
主用户专业知识库检索 Provider。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from src.config import is_primary_sender_id
from src.memory.context_provider import ContextProvider, ContextStrategy
from src.owner_bootstrap.compile import is_owner_bootstrap_active
from src.owner_bootstrap import knowledge

if TYPE_CHECKING:
    from src.pipeline import ChatContext


class OwnerKnowledgeProvider(ContextProvider):
    def __init__(self):
        super().__init__("owner_knowledge", ContextStrategy.REPLACE)

    async def provide(self, ctx: "ChatContext") -> str | None:
        if not is_owner_bootstrap_active() or not knowledge.KNOWLEDGE_CHUNKS_PATH.exists():
            return None

        query = (ctx.user_message or "").strip()
        if not query:
            return None

        is_owner = is_primary_sender_id(ctx.sender_id)
        result = await asyncio.to_thread(
            knowledge.retrieve_owner_knowledge, query, include_private=is_owner
        )
        items = list(result.get("items", []) or [])
        if not items:
            return None

        title = "## 主用户知识命中" if is_owner else "## 相关专业知识"
        lines = [
            title,
            "",
            f"命中模式: {result.get('mode', 'local')}",
        ]

        recommended_skills = list(result.get("recommended_skills", []) or [])
        if recommended_skills:
            lines.extend(
                [
                    "",
                    "相关技能命中：如果需要具体执行流程，优先调用这些技能：",
                    f"- {', '.join(f'`{name}`' for name in recommended_skills)}",
                ]
            )

        lines.extend(["", "优先参考以下命中知识，不要泛化到无关经验：", ""])
        for item in items:
            lines.append(
                f"- [{item['doc_type']} | {item['section']}] "
                f"{item['text']}"
            )
        return "\n".join(lines)
