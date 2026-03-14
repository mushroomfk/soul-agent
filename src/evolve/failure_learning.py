"""
失败经验积累：从 negative 进化事件中提取反模式（anti-patterns）。
与 experience.py（只蒸馏成功经验）互补，形成完整的经验学习闭环。

存储格式：anti_patterns.jsonl，每条记录包含失败模式、规避策略、知识盲区主题。
两个入口：
  - learn_from_failure(): 实时调用（engine._run_evolution 中 outcome=negative 时）
  - distill_daily_failures(): 每日批量调用（engine.evolve_daily 中）
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from src.config import MEMORY_DIR
from src.utils.logger import logger
from src.utils.safe_io import safe_append_jsonl, safe_write_text

# 反模式存储路径
ANTI_PATTERNS_FILE = MEMORY_DIR / "evolution" / "anti_patterns.jsonl"

# 保留上限（FIFO，超出则裁剪旧记录）
MAX_ANTI_PATTERNS = 100

# LLM 提取反模式的 system prompt
FAILURE_EXTRACT_SYSTEM = """你是一个失败经验分析助手。从以下失败事件中提取一条「反模式」——即应该避免的行为模式。

分析要点：
1. pattern: 一句话描述失败的行为模式（是什么导致了失败）
2. category: 分类（tool_usage=工具使用错误, expression=不当表达, strategy=策略失误, knowledge_gap=知识盲区）
3. avoidance: 一句话描述如何避免（下次遇到类似情况应该怎么做）
4. gap_topic: 如果失败暴露了知识盲区，给出应该补充学习的主题（字符串或 null）

严格输出 JSON：
{"pattern": "...", "category": "...", "avoidance": "...", "gap_topic": "..." | null}"""


async def learn_from_failure(
    signals_snapshot: list[dict],
    action_taken: str,
    event_id: str,
) -> dict[str, Any] | None:
    """
    实时失败学习：从单个 negative 事件中提取反模式。
    由 evolve/engine.py 的 _run_evolution() 在 outcome=negative 时调用。

    参数:
        signals_snapshot: 触发本次进化的信号快照
        action_taken: 进化尝试执行的变更描述
        event_id: 关联的 EvolutionEvent ID

    返回:
        提取的反模式 dict，或 None（提取失败时）
    """
    # 构建失败上下文
    signal_parts = []
    for s in signals_snapshot[-5:]:
        if isinstance(s, dict):
            signal_parts.append(f"{s.get('type', '?')}: {s.get('detail', '')[:60]}")
        elif isinstance(s, str):
            # events.jsonl 中存储的是精简版（仅类型字符串）
            signal_parts.append(s)
    signal_desc = "; ".join(signal_parts)
    context = (
        f"失败的进化行动: {action_taken[:300]}\n"
        f"触发信号: {signal_desc}"
    )

    anti_pattern = await _llm_extract_anti_pattern(context)
    if not anti_pattern:
        return None

    # 补充元数据
    anti_pattern["id"] = f"ap_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"
    anti_pattern["source_event_id"] = event_id
    anti_pattern["created_at"] = datetime.now().isoformat()

    _save_anti_pattern(anti_pattern)
    logger.info(
        f"失败学习: 提取反模式 [{anti_pattern.get('category', '?')}] "
        f"{anti_pattern.get('pattern', '')[:50]}"
    )
    return anti_pattern


async def distill_daily_failures() -> int:
    """
    每日批量失败蒸馏：扫描近期 negative 事件中尚未提取反模式的。
    由 evolve/engine.py 的 evolve_daily() 调用。

    返回提取的反模式数量。
    """
    from src.evolve.genes import load_recent_events

    events = load_recent_events(limit=50)
    existing_event_ids = _load_existing_event_ids()

    # 筛选 negative 事件中尚未处理的
    pending = [
        e for e in events
        if e.get("outcome") == "negative"
        and e.get("id", "") not in existing_event_ids
    ]

    if not pending:
        return 0

    count = 0
    for evt in pending[:5]:  # 每日最多处理 5 个，控制 LLM 调用量
        signals = evt.get("signals_snapshot", [])
        action = evt.get("action_taken", "")
        event_id = evt.get("id", "")

        if not action:
            continue

        result = await learn_from_failure(signals, action, event_id)
        if result:
            count += 1

    if count:
        logger.info(f"每日失败蒸馏: 提取 {count} 条反模式")
    return count


def get_recent_anti_patterns(limit: int = 5) -> str:
    """
    获取近期反模式的文本摘要，用于注入进化自省 prompt。
    返回格式化的字符串（空字符串表示无记录）。
    """
    patterns = _load_anti_patterns()
    if not patterns:
        return ""

    recent = patterns[-limit:]
    lines = []
    for p in recent:
        category = p.get("category", "?")
        pattern = p.get("pattern", "")
        avoidance = p.get("avoidance", "")
        lines.append(f"- [{category}] {pattern} → 应该: {avoidance}")

    return "\n".join(lines)


def cleanup_anti_patterns() -> int:
    """
    清理反模式库：保留最近 MAX_ANTI_PATTERNS 条。
    由 evolve/engine.py 的 evolve_weekly() 调用。
    返回清理的条数。
    """
    patterns = _load_anti_patterns()
    if len(patterns) <= MAX_ANTI_PATTERNS:
        return 0

    trimmed = len(patterns) - MAX_ANTI_PATTERNS
    patterns = patterns[-MAX_ANTI_PATTERNS:]
    _rewrite_anti_patterns(patterns)
    logger.info(f"反模式库清理: 裁剪 {trimmed} 条旧记录")
    return trimmed


def get_gap_topics() -> list[str]:
    """
    提取所有反模式中的知识盲区主题（gap_topic），供好奇心选题使用。
    返回去重后的主题列表（最近 20 条中的非空 gap_topic）。
    """
    patterns = _load_anti_patterns()
    topics = []
    seen = set()
    for p in patterns[-20:]:
        topic = p.get("gap_topic")
        if topic and topic not in seen:
            topics.append(topic)
            seen.add(topic)
    return topics


# ── 内部函数 ──────────────────────────────────


async def _llm_extract_anti_pattern(context: str) -> dict[str, Any] | None:
    """调用 evolve_llm_call（带降级链）从失败上下文中提取反模式"""
    try:
        from src.evolve.engine import evolve_llm_call
        text = await evolve_llm_call(
            messages=[
                {"role": "system", "content": FAILURE_EXTRACT_SYSTEM},
                {"role": "user", "content": context},
            ],
            max_tokens=250,
            temperature=0.3,
        )
        if not text:
            return None

        # 鲁棒 JSON 解析
        from src.utils.json_repair import extract_json_from_llm
        data = extract_json_from_llm(text)

        if not data or "pattern" not in data:
            logger.debug("失败学习 LLM 未返回合法 JSON，跳过")
            return None

        return data

    except Exception as e:
        logger.debug(f"失败学习 LLM 调用异常: {e}")
        return None


def _save_anti_pattern(record: dict[str, Any]) -> None:
    """追加一条反模式记录到 JSONL 文件"""
    ANTI_PATTERNS_FILE.parent.mkdir(parents=True, exist_ok=True)
    safe_append_jsonl(ANTI_PATTERNS_FILE, record)


def _load_anti_patterns() -> list[dict[str, Any]]:
    """加载所有反模式记录"""
    if not ANTI_PATTERNS_FILE.exists():
        return []
    try:
        lines = ANTI_PATTERNS_FILE.read_text(encoding="utf-8").strip().splitlines()
        return [json.loads(line) for line in lines if line.strip()]
    except Exception as e:
        logger.warning(f"反模式库加载失败: {e}")
        return []


def _load_existing_event_ids() -> set[str]:
    """加载已关联的 source_event_id 集合（用于去重）"""
    patterns = _load_anti_patterns()
    return {p.get("source_event_id", "") for p in patterns}


def _rewrite_anti_patterns(patterns: list[dict[str, Any]]) -> None:
    """重写整个反模式文件（用于清理裁剪）"""
    ANTI_PATTERNS_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(p, ensure_ascii=False) for p in patterns]
    safe_write_text(ANTI_PATTERNS_FILE, "\n".join(lines) + "\n")
