"""
变体测试层（P2）
科学家/裁判 双角色变体测试 + 自我质疑（构造假想场景测弱点）。
仅周度运行，控制 LLM 调用成本。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from src.config import AI_GENERATED_DIR, memory_config
from src.utils.logger import logger

from src.evolve.genes import record_event, load_recent_events
from src.evolve.engine import _load_state


# ── 自我质疑 ──────────────────────────────────

SELF_QUESTION_SYSTEM = """你是 Bot 的自我审视意识。你需要构造 2-3 个假想场景来测试自己的弱点。

每个场景包含:
1. situation: 一个可能遇到的挑战性对话场景
2. expected_weakness: 你认为自己在这个场景中可能的弱点
3. signal_type: 这个弱点对应的信号类型（opportunity / stagnation / user_need）

输出 JSON 数组:
[
  {"situation": "...", "expected_weakness": "...", "signal_type": "opportunity"},
  ...
]

基于你当前的性格配置和策略库来思考薄弱环节。不要生成过于笼统的场景。"""


async def self_question() -> int:
    """
    自我质疑：LLM 构造假想场景，识别弱点，生成 opportunity 信号。
    返回生成的信号数。
    """
    # 读取当前人设和策略上下文
    personality_text = ""
    personality_path = AI_GENERATED_DIR / "personality.md"
    if personality_path.exists():
        personality_text = personality_path.read_text(encoding="utf-8")[:500]

    strategies_text = ""
    if memory_config.strategies_file.exists():
        strategies_text = memory_config.strategies_file.read_text(encoding="utf-8")[-500:]

    user_content = (
        f"当前性格配置:\n{personality_text}\n\n"
        f"当前策略库摘要:\n{strategies_text}"
    )

    try:
        from src.evolve.engine import evolve_llm_call
        text = await evolve_llm_call(
            messages=[
                {"role": "system", "content": SELF_QUESTION_SYSTEM},
                {"role": "user", "content": user_content},
            ],
            max_tokens=400,
            temperature=0.5,
        )
        if not text:
            return 0

        scenarios = json.loads(text)
        if not isinstance(scenarios, list):
            return 0

        # 将弱点注入信号缓存
        state = _load_state()
        recent_signals = state.get("recent_signals", [])
        count = 0

        for s in scenarios[:3]:
            if not isinstance(s, dict):
                continue
            signal = {
                "type": s.get("signal_type", "opportunity"),
                "source": "self_question",
                "detail": f"自我质疑: {s.get('expected_weakness', '')[:80]}",
                "context": s.get("situation", "")[:100],
                "timestamp": datetime.now().isoformat(),
                "urgency": 0.2,
            }
            recent_signals.append(signal)
            count += 1

        state["recent_signals"] = recent_signals[-50:]
        from src.evolve.engine import _save_state
        _save_state(state)

        if count:
            logger.info(f"自我质疑: 生成 {count} 条 opportunity 信号")
            record_event({
                "gene_id": "self_question",
                "intent": "self_question",
                "trigger": "weekly",
                "action_taken": f"构造 {count} 个假想场景",
                "outcome": "neutral",
                "confidence": 0.0,
                "dimensions_changed": 0,
                "signals_snapshot": [],
            })

        return count

    except Exception as e:
        logger.warning(f"自我质疑异常: {e}")
        return 0


# ── 变体测试（科学家/裁判）──────────────────

SCIENTIST_SYSTEM = """你是 Bot 的进化科学家。基于近期进化事件和策略库，
提出 1-2 个改进假说。每个假说包含:
1. hypothesis: 假说描述
2. proposed_change: 建议的具体变更
3. expected_improvement: 预期效果
4. risk: 潜在风险

输出 JSON 数组:
[{"hypothesis": "...", "proposed_change": "...", "expected_improvement": "...", "risk": "..."}, ...]

如果近期表现良好不需要变更，返回空数组 []。"""

JUDGE_SYSTEM = """你是 Bot 的进化裁判。对科学家提出的假说进行评估：
- approve: 批准执行
- reject: 拒绝（说明理由）
- defer: 暂缓（需要更多数据）

对每个假说返回:
[{"hypothesis_idx": 0, "verdict": "approve/reject/defer", "reason": "..."}]"""


async def run_weekly_test() -> int:
    """
    周度变体测试：科学家提出假说，裁判评估。
    仅记录结果，不自动执行变更（留给 engine 下一轮自省消费）。
    返回批准的假说数。
    """
    # 收集近期事件
    recent_events = load_recent_events(limit=10)
    if not recent_events:
        return 0

    event_summaries = []
    for evt in recent_events[-5:]:
        outcome = evt.get("outcome", "")
        action = (evt.get("action_taken") or "")[:60]
        event_summaries.append(f"[{outcome}] {action}")

    scientist_input = "近期进化事件:\n" + "\n".join(event_summaries)

    try:
        from src.evolve.engine import evolve_llm_call

        # 科学家提出假说
        sci_text = await evolve_llm_call(
            messages=[
                {"role": "system", "content": SCIENTIST_SYSTEM},
                {"role": "user", "content": scientist_input},
            ],
            max_tokens=400,
            temperature=0.5,
        )
        if not sci_text:
            return 0

        hypotheses = json.loads(sci_text)
        if not isinstance(hypotheses, list) or not hypotheses:
            return 0

        # 裁判评估
        judge_input = f"科学家假说:\n{json.dumps(hypotheses, ensure_ascii=False)}"
        judge_text = await evolve_llm_call(
            messages=[
                {"role": "system", "content": JUDGE_SYSTEM},
                {"role": "user", "content": judge_input},
            ],
            max_tokens=300,
            temperature=0.2,
        )
        if not judge_text:
            return 0

        verdicts = json.loads(judge_text)
        if not isinstance(verdicts, list):
            return 0

        approved = 0
        state = _load_state()
        recent_signals = state.get("recent_signals", [])

        for v in verdicts:
            if not isinstance(v, dict):
                continue
            if v.get("verdict") == "approve":
                approved += 1
                idx = v.get("hypothesis_idx", 0)
                hyp = hypotheses[idx] if idx < len(hypotheses) else {}
                recent_signals.append({
                    "type": "opportunity",
                    "source": "variant_test",
                    "detail": f"批准假说: {hyp.get('hypothesis', '')[:60]}",
                    "context": hyp.get("proposed_change", "")[:80],
                    "timestamp": datetime.now().isoformat(),
                    "urgency": 0.3,
                })

        if approved:
            state["recent_signals"] = recent_signals[-50:]
            from src.evolve.engine import _save_state
            _save_state(state)

        record_event({
            "gene_id": "variant_test",
            "intent": "variant_test",
            "trigger": "weekly",
            "action_taken": f"提出 {len(hypotheses)} 假说，批准 {approved} 条",
            "outcome": "neutral",
            "confidence": 0.0,
            "dimensions_changed": 0,
            "signals_snapshot": [],
        })

        logger.info(f"变体测试: {len(hypotheses)} 假说, {approved} 批准")
        return approved

    except Exception as e:
        logger.warning(f"变体测试异常: {e}")
        return 0
