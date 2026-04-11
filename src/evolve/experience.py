"""
经验蒸馏层（P1）
从 positive EvolutionEvent 中提炼可复用原则，写入 strategies.md。
提供 Capsule 经验注入自省 prompt 的能力。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from src.config import memory_config
from src.utils.logger import logger

from src.evolve.genes import load_recent_events, load_capsules


DISTILL_SYSTEM = """你是一个经验总结专家。下面是近期成功的进化事件（Gene 触发并产生了正面效果）。
请从中提炼 1-2 条可复用的运营/沟通原则（每条一句话）。

要求：
- 提炼的原则要具体、可执行，不要空泛
- 如果事件没有可提炼的通用原则，回复空数组 []
- 输出 JSON 数组格式: ["原则1", "原则2"]
- 不要重复已有的策略"""


async def distill_daily() -> int:
    """
    每日蒸馏：将 positive 事件转化为可复用原则，追加到 strategies.md。
    返回蒸馏条数。
    """
    events = load_recent_events(limit=20)
    positive_events = [e for e in events if e.get("outcome") == "positive"]

    if not positive_events:
        return 0

    # 构建蒸馏输入
    event_summaries = []
    for evt in positive_events[-5:]:
        action = evt.get("action_taken", "")[:100]
        gene_id = evt.get("gene_id", "")
        event_summaries.append(f"- Gene[{gene_id}]: {action}")

    if not event_summaries:
        return 0

    # 加载已有策略防重复
    existing = ""
    if memory_config.strategies_file.exists():
        existing = memory_config.strategies_file.read_text(encoding="utf-8")

    user_content = (
        "成功事件:\n" + "\n".join(event_summaries) +
        f"\n\n已有策略摘要（避免重复）:\n{existing[-500:]}"
    )

    try:
        from src.evolve.engine import evolve_llm_call
        text = await evolve_llm_call(
            messages=[
                {"role": "system", "content": DISTILL_SYSTEM},
                {"role": "user", "content": user_content},
            ],
            max_tokens=200,
            temperature=0.3,
        )
        if not text:
            return 0

        from src.utils.json_repair import extract_json_from_llm
        principles = extract_json_from_llm(text)
        if not isinstance(principles, list) or not principles:
            return 0

        from src.memory.procedural import append_realtime_strategy
        from src.memory.timeline import log_evolve
        count = 0
        for p in principles:
            if isinstance(p, str) and p.strip():
                append_realtime_strategy(p.strip(), public=True)
                log_evolve("experience_distill", p.strip(), "daily_distill")
                count += 1

        if count:
            logger.info(f"经验蒸馏: 提炼 {count} 条原则")
        return count

    except Exception as e:
        logger.warning(f"经验蒸馏异常: {e}")
        return 0


async def cleanup() -> None:
    """
    周清理：清理过期 Capsule（保留最近 50 条）。
    dead_ends 清理暂缓（P2 variants 引入后实现）。
    """
    capsules = load_capsules()
    if len(capsules) <= 50:
        return

    trimmed = capsules[-50:]
    from src.evolve.genes import CAPSULES_FILE, _ensure_dir
    from src.utils.safe_io import safe_write_json
    _ensure_dir()
    safe_write_json(CAPSULES_FILE, {"capsules": trimmed})
    logger.info(f"Capsule 清理: 保留 50 条，清理 {len(capsules) - 50} 条")
