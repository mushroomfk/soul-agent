"""
元进化层（P2）
最高层自省：优化进化机制本身。
每两周检查一次，可调整:
  - EVOLVE_SYSTEM prompt（存入 state.json.evolve_prompt_override）
  - 策略预设参数
  - 评估标准
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from src.utils.logger import logger

from src.evolve.genes import load_recent_events, record_event
from src.evolve.engine import _load_state, _save_state, EVOLVE_SYSTEM


META_EVOLVE_INTERVAL_DAYS = 14
MAX_PROMPT_OVERRIDE_LENGTH = 3000

META_SYSTEM = """你是 Bot 的元进化意识 —— 你的任务是审视和优化进化机制本身。

以下是近期进化事件的统计数据。请分析进化系统的表现，判断是否需要调整。

你可以调整:
1. evolve_prompt_patch: 对自省 prompt 的优化建议（一段补充文本，追加到现有 prompt 后面）。若无需调整则留空。
2. strategy_weight_adjustments: 对策略预设权重的微调建议。格式 {"preset_name": {"intent": new_weight}}。若无需调整则 null。
3. meta_insight: 对进化系统的观察总结（一句话）。

输出 JSON:
{
  "evolve_prompt_patch": "",
  "strategy_weight_adjustments": null,
  "meta_insight": "..."
}

保守原则: 如果进化系统运行正常（positive 比例 > 30%，negative < 20%），不做调整。"""


async def maybe_meta_evolve() -> bool:
    """
    检查是否到了元进化周期，是则执行。
    返回是否执行了元进化。
    """
    state = _load_state()
    last_meta = state.get("stats", {}).get("last_meta_evolve", "")

    if last_meta:
        try:
            last_dt = datetime.fromisoformat(last_meta)
            if (datetime.now() - last_dt).days < META_EVOLVE_INTERVAL_DAYS:
                return False
        except (ValueError, TypeError):
            pass

    # 收集统计
    events = load_recent_events(limit=50)
    if len(events) < 10:
        logger.debug("元进化: 事件不足 10 条，跳过")
        return False

    outcome_counts: dict[str, int] = {}
    for evt in events:
        outcome = evt.get("outcome", "unknown")
        outcome_counts[outcome] = outcome_counts.get(outcome, 0) + 1

    total = sum(outcome_counts.values())
    stats_text = ", ".join(f"{k}: {v}({v/total*100:.0f}%)" for k, v in outcome_counts.items())

    user_content = (
        f"近期 {total} 条进化事件分布: {stats_text}\n\n"
        f"当前自省 prompt 长度: {len(EVOLVE_SYSTEM)} 字符\n"
        f"当前 prompt override: {'有' if state.get('evolve_prompt_override') else '无'}"
    )

    try:
        from src.evolve.engine import evolve_llm_call
        text = await evolve_llm_call(
            messages=[
                {"role": "system", "content": META_SYSTEM},
                {"role": "user", "content": user_content},
            ],
            max_tokens=400,
            temperature=0.3,
        )
        if not text:
            return False

        data = json.loads(text)
        changed = False

        # 应用 prompt patch（带长度上限）
        patch = (data.get("evolve_prompt_patch") or "").strip()
        if patch:
            current_override = state.get("evolve_prompt_override") or EVOLVE_SYSTEM
            new_override = current_override + "\n\n" + patch
            if len(new_override) > MAX_PROMPT_OVERRIDE_LENGTH:
                logger.info(f"元进化: prompt 已达上限 {MAX_PROMPT_OVERRIDE_LENGTH} 字符，跳过 patch")
            else:
                state["evolve_prompt_override"] = new_override
                changed = True
                logger.info(f"元进化: prompt patch 应用 (+{len(patch)} 字符, 总长 {len(new_override)})")

        # 应用策略权重调整
        weight_adj = data.get("strategy_weight_adjustments")
        if weight_adj and isinstance(weight_adj, dict):
            from src.evolve.mutation import STRATEGY_PRESETS
            for preset_name, adjustments in weight_adj.items():
                if preset_name in STRATEGY_PRESETS and isinstance(adjustments, dict):
                    for intent, new_weight in adjustments.items():
                        if intent in STRATEGY_PRESETS[preset_name] and isinstance(new_weight, (int, float)):
                            clamped = max(0.05, min(0.9, new_weight))
                            STRATEGY_PRESETS[preset_name][intent] = round(clamped, 2)
                            changed = True

        # 记录
        insight = data.get("meta_insight", "")
        state.setdefault("stats", {})["last_meta_evolve"] = datetime.now().isoformat()
        _save_state(state)

        record_event({
            "gene_id": "meta_evolve",
            "intent": "meta_evolution",
            "trigger": "weekly",
            "action_taken": f"元进化: {insight[:80]}",
            "outcome": "neutral",
            "confidence": 0.0,
            "dimensions_changed": 1 if changed else 0,
            "signals_snapshot": [],
        })

        logger.info(f"元进化完成: changed={changed}, insight={insight[:60]}")
        return changed

    except Exception as e:
        logger.warning(f"元进化异常: {e}")
        return False
