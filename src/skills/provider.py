"""
技能上下文注入（SkillContextProvider）
实现 ContextProvider 接口，将技能信息注入 system_prompt。

两层注入策略：
    L0: 始终注入所有 active 技能的索引摘要（name + description + triggers）
    L1: 当 Agent 调用 activate_skill 后，通过工具返回完整内容
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.memory.context_provider import ContextProvider, ContextStrategy
from src.skills.loader import SkillRegistry

if TYPE_CHECKING:
    from src.pipeline import ChatContext


class SkillContextProvider(ContextProvider):
    """
    技能上下文 Provider。

    注入内容：
    - L0 索引（所有 active 技能的名称 + 描述 + 触发词，始终注入）
    - 路由提示（告诉 Agent 可以调用 activate_skill 工具加载完整指引）
    """

    def __init__(self, registry: SkillRegistry):
        super().__init__("skills", ContextStrategy.REPLACE)
        self._registry = registry

    async def provide(self, ctx: "ChatContext") -> str | None:
        l0_index = self._registry.get_l0_index()
        if not l0_index:
            return None

        parts = [
            "## 可用技能",
            "",
            l0_index,
            "",
            "当用户需求匹配某个技能时，调用 `activate_skill` 工具加载完整执行指引。",
        ]
        return "\n".join(parts)
