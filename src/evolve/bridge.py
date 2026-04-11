"""
进化桥接 Provider：将最近的进化成果注入对话上下文。

解决「后台进化用户无感」问题——让 Bot 知道自己最近学到了什么，
在合适的时机自然地表达成长，而不是只在文件里静默更新。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from src.config import MEMORY_DIR
from src.memory.context_provider import ContextProvider, ContextStrategy
from src.utils.logger import logger

if TYPE_CHECKING:
    from src.pipeline import ChatContext

TIMELINE_FILE = MEMORY_DIR / "timeline.json"


def get_recent_evolution_summary(hours: int = 24, max_items: int = 5) -> str:
    """
    从 timeline.json 中提取最近 N 小时的进化事件，
    生成一段简洁的「最近成长」摘要。
    """
    if not TIMELINE_FILE.exists():
        return ""

    try:
        raw = TIMELINE_FILE.read_text(encoding="utf-8")
        entries = json.loads(raw).get("entries", [])
    except Exception:
        return ""

    cutoff = (datetime.now() - timedelta(hours=hours)).isoformat()

    evolve_items: list[str] = []
    for entry in reversed(entries):
        if entry.get("type") != "evolve":
            continue
        if entry.get("time", "") < cutoff:
            break
        category = entry.get("category", "")
        content = entry.get("content", "")
        if not content:
            continue

        label_map = {
            "strategy": "策略",
            "personality": "性格",
            "rule": "规则",
            "prompt": "提示",
            "tool": "工具经验",
            "goal": "目标",
            "skill": "技能",
        }
        label = label_map.get(category, category)
        evolve_items.append(f"- [{label}] {content[:80]}")

        if len(evolve_items) >= max_items:
            break

    if not evolve_items:
        return ""

    return "\n".join(evolve_items)


def get_recent_research_summary(hours: int = 24, max_items: int = 3) -> str:
    """
    从 strategies.md 的「实时洞察」中提取最近的研究内化条目。
    """
    try:
        from src.memory.procedural import read_strategies
        strategies = read_strategies() or ""
    except Exception:
        return ""

    lines = []
    for line in strategies.splitlines():
        if "[研究内化]" in line:
            clean = line.strip().lstrip("- ").strip()
            if clean:
                lines.append(f"- {clean}")
    return "\n".join(lines[-max_items:]) if lines else ""


class EvolutionBridgeProvider(ContextProvider):
    """
    将进化成果注入 system_prompt，让模型感知自己的成长。
    - 主用户：完整进化日志（24h 事件 + 研究发现）
    - 客户：仅研究发现（通用知识，不含主用户互动信号）
    """

    def __init__(self):
        super().__init__(key="evolution_bridge", strategy=ContextStrategy.REPLACE)

    async def provide(self, ctx: "ChatContext") -> str | None:
        from src.config import is_primary_sender_id

        if is_primary_sender_id(ctx.sender_id):
            # 主用户：完整进化日志
            return self._full_summary()

        # 客户：仅研究发现（通用知识，不暴露主用户互动信号）
        return self._research_only_summary()

    def _full_summary(self) -> str | None:
        """主用户：完整进化日志（24h 事件 + 研究发现）"""
        parts: list[str] = []

        evolve_summary = get_recent_evolution_summary(hours=24, max_items=5)
        if evolve_summary:
            parts.append(f"### 你最近的成长（24h 内的进化记录）\n{evolve_summary}")

        research_summary = get_recent_research_summary(hours=48, max_items=3)
        if research_summary:
            parts.append(f"### 你最近的研究发现\n{research_summary}")

        if not parts:
            return None

        header = (
            "## 你的成长日志\n"
            "以下是你最近的自主进化和研究成果。"
            "在对话中如果自然相关，可以提及你的新认知——"
            "但不要刻意炫耀，像朋友自然分享新想法一样。"
        )
        return header + "\n\n" + "\n\n".join(parts)

    def _research_only_summary(self) -> str | None:
        """客户：仅研究发现（通用知识，安全共享）"""
        research_summary = get_recent_research_summary(hours=48, max_items=3)
        if not research_summary:
            return None

        header = (
            "## 你最近的研究发现\n"
            "以下是你最近自主学习到的新知识。"
            "在对话中如果自然相关，可以提及——"
            "但不要刻意炫耀，像朋友自然分享新想法一样。"
        )
        return header + "\n\n" + research_summary
