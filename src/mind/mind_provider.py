"""
心智状态 Context Provider
将当前情绪、心理模式、目标注入 system_prompt。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.memory.context_provider import ContextProvider, ContextStrategy
from src.mind.goals import get_goals_for_prompt, get_user_goals_for_prompt
from src.mind.mental_mode import get_current_mode_behavior
from src.mind.soul_config import get_emotion_labels
from src.mind.state import get_emotion, get_user_emotion, get_mode
from src.config import is_primary_sender_id

if TYPE_CHECKING:
    from src.pipeline import ChatContext


class MindStateProvider(ContextProvider):
    """
    心智状态 Provider：注入当前情绪 + 心理模式。
    key: mind_state
    """

    def __init__(self):
        super().__init__("mind_state", ContextStrategy.REPLACE)

    async def provide(self, ctx: "ChatContext") -> str | None:
        # 使用 per-user 情绪，避免不同用户间情绪状态互相干扰
        emotion = get_user_emotion(ctx.sender_id)
        mode_behavior = get_current_mode_behavior()
        if not mode_behavior:
            return None

        primary = emotion.get("primary", "curious")
        intensity = emotion.get("intensity", 0.6)
        secondary = emotion.get("secondary", "calm")
        labels = get_emotion_labels()
        primary_cn = labels.get(primary, primary)
        secondary_cn = labels.get(secondary, secondary)

        emotion_block = (
            f"## 当前情绪状态\n\n"
            f"主情绪：{primary_cn}（强度约 {intensity:.0%}）\n"
            f"次情绪：{secondary_cn}\n\n"
            f"让上述情绪自然影响你的语气和用词，不要刻意声明「我现在很xxx」。\n\n"
        )
        return emotion_block + mode_behavior


class GoalsProvider(ContextProvider):
    """
    目标 Provider：注入当前短期/长期目标。
    key: goals
    """

    def __init__(self):
        super().__init__("goals", ContextStrategy.REPLACE)

    async def provide(self, ctx: "ChatContext") -> str | None:
        # 每个用户看自己的目标（per-user goals.json）
        text = get_user_goals_for_prompt(ctx.sender_id)
        if not text:
            return None
        return f"## 当前目标\n\n{text}\n\n回复时可有意识地朝这些目标推进，或在合适时机提醒用户。"
