"""
归因分析层（P1）
评估 EvolutionEvent 的真实效果：
  - 使用代理指标（对话留存率、正面反馈率、工具错误率、里程碑触发）
  - 更新 Gene 的 success_rate
  - 对 positive 事件生成 Capsule
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from src.config import MEMORY_DIR
from src.utils.logger import logger

from src.evolve.genes import (
    load_recent_events,
    refine_gene_outcome,
    save_capsule,
    EVENTS_FILE,
)


EVAL_WINDOW_HOURS = 24


async def evaluate_pending_events() -> int:
    """
    扫描 events.jsonl 中 outcome=tentative_positive 的事件，
    对已过评估窗口（>24h）的事件进行归因评估。
    返回评估的事件数。
    """
    events = load_recent_events(limit=50)
    now = datetime.now()
    evaluated = 0

    for evt in events:
        if evt.get("outcome") != "tentative_positive":
            continue

        ts = evt.get("timestamp", "")
        if not ts:
            continue

        try:
            evt_time = datetime.fromisoformat(ts)
        except (ValueError, TypeError):
            continue

        # 未过评估窗口
        if (now - evt_time).total_seconds() < EVAL_WINDOW_HOURS * 3600:
            continue

        # 收集评估窗口内的指标
        metrics = _collect_metrics(evt_time, EVAL_WINDOW_HOURS)
        outcome = _judge_outcome(metrics)

        # 精炼 Gene（不递增 use_count，P0 已计过）
        gene_id = evt.get("gene_id", "")
        if gene_id and gene_id != "no_match":
            refine_gene_outcome(gene_id, outcome)

        # positive -> 生成 Capsule
        if outcome == "positive" and gene_id:
            save_capsule({
                "id": f"cap_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
                "gene_id": gene_id,
                "event_id": evt.get("id", ""),
                "action_taken": evt.get("action_taken", ""),
                "outcome_metrics": metrics,
                "created_at": now.isoformat(),
            })

        # 更新事件 outcome（重写 events.jsonl 中该条）
        evt["outcome"] = outcome
        evaluated += 1

    if evaluated:
        _rewrite_events(events)
        logger.info(f"归因评估完成: {evaluated} 条事件")

    return evaluated


def _collect_metrics(since: datetime, hours: int) -> dict[str, Any]:
    """
    收集指定时间窗口内的代理指标。
    利用 timeline.json 统计对话频率和进化事件。
    """
    from src.memory.timeline import _load_entries

    cutoff_start = since.isoformat()
    cutoff_end = (since + timedelta(hours=hours)).isoformat()

    entries = _load_entries()
    window = [
        e for e in entries
        if cutoff_start <= e.get("time", "") <= cutoff_end
    ]

    chat_count = sum(1 for e in window if e.get("type") == "chat")
    evolve_count = sum(1 for e in window if e.get("type") == "evolve")

    # 从 state.json 获取信号窗口
    from src.evolve.engine import _load_state
    state = _load_state()
    recent = state.get("recent_signals", [])
    window_signals = [
        s for s in recent
        if cutoff_start <= s.get("timestamp", "") <= cutoff_end
    ]
    error_count = sum(1 for s in window_signals if s.get("type") == "error")
    success_count = sum(1 for s in window_signals if s.get("type") == "success")

    return {
        "chat_count": chat_count,
        "evolve_count": evolve_count,
        "error_count": error_count,
        "success_count": success_count,
        "positive_ratio": round(success_count / max(chat_count, 1), 2),
        "error_ratio": round(error_count / max(chat_count, 1), 2),
    }


def _judge_outcome(metrics: dict[str, Any]) -> str:
    """根据指标判定最终 outcome"""
    positive_ratio = metrics.get("positive_ratio", 0)
    error_ratio = metrics.get("error_ratio", 0)

    if error_ratio > 0.3:
        return "negative"
    if positive_ratio > 0.2:
        return "positive"
    return "neutral"


def _rewrite_events(events: list[dict]) -> None:
    """将更新后的事件列表重写回 events.jsonl"""
    from src.utils.safe_io import safe_write_text
    lines = [json.dumps(evt, ensure_ascii=False) for evt in events]
    safe_write_text(EVENTS_FILE, "\n".join(lines) + "\n")
