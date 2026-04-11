"""
信号感知层
从对话上下文中提取结构化信号，驱动进化决策。

实时模式（纯规则，零延迟）：每轮 after_chat 调用。
深度上下文：生成信号统计摘要，注入自省 prompt 由 LLM 一次性完成。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.pipeline import ChatContext


@dataclass
class Signal:
    type: str       # error / success / tool_combo / user_need / urgent
    source: str     # "realtime" / "deep"
    detail: str
    context: str
    timestamp: str
    urgency: float  # 0.0-1.0，urgent 类型 >= 0.8
    sender_id: str = ""  # 产生该信号的用户 ID，用于区分主用户与客户

    def to_dict(self) -> dict:
        return asdict(self)


# 用户否定词（触发 urgent）
_NEGATIVE_KEYWORDS = (
    "不对", "搞错了", "错了", "不是这样", "别这样", "不行",
    "有问题", "搞砸了", "乱来", "不满意", "太差了",
)

# 用户正面反馈词（排除 "可以" 等在疑问句中非正面含义的词）
_POSITIVE_KEYWORDS = (
    "谢谢", "太好了", "不错", "厉害", "牛", "棒",
    "很好", "感谢", "有帮助", "正好需要",
    "学到了", "涨知识", "赞",
)

# 用户需求暗示词
_NEED_KEYWORDS = (
    "怎么", "如何", "能不能", "帮我", "想要",
    "有没有", "可以", "需要", "请", "麻烦",
)


def extract_realtime(ctx: "ChatContext", recent_signals: list[dict]) -> list[Signal]:
    """
    纯规则实时信号提取。每轮 after_chat 调用，零延迟。

    参数:
        ctx: 当前对话上下文
        recent_signals: state.json 中的最近信号历史（用于判断连续 error）
    """
    now = datetime.now().isoformat()
    user_msg = (ctx.user_message or "").strip()
    reply = (ctx.reply or "").strip()
    tools_used = getattr(ctx, "tools_used", []) or []
    sid = getattr(ctx, "sender_id", "") or ""
    signals: list[Signal] = []

    # --- error: 工具调用失败 / 回复含失败关键词 ---
    has_error = False
    error_hints = ("失败", "出错", "异常", "抱歉.*无法", "没有找到", "暂时不能", "报错")
    for hint in error_hints:
        if re.search(hint, reply):
            has_error = True
            signals.append(Signal(
                type="error", source="realtime",
                detail=f"回复含失败关键词: {hint}",
                context=reply[:100], timestamp=now, urgency=0.4,
                sender_id=sid,
            ))
            break

    if "error" in " ".join(tools_used).lower() or "失败" in " ".join(tools_used):
        has_error = True
        signals.append(Signal(
            type="error", source="realtime",
            detail=f"工具调用异常: {tools_used}",
            context=user_msg[:100], timestamp=now, urgency=0.5,
            sender_id=sid,
        ))

    # --- success: 用户正面反馈 ---
    for kw in _POSITIVE_KEYWORDS:
        if kw in user_msg:
            signals.append(Signal(
                type="success", source="realtime",
                detail=f"用户正面反馈: {kw}",
                context=user_msg[:100], timestamp=now, urgency=0.0,
                sender_id=sid,
            ))
            break

    # --- tool_combo: 工具调用组合 ---
    if len(tools_used) >= 2:
        combo = " -> ".join(tools_used)
        signals.append(Signal(
            type="tool_combo", source="realtime",
            detail=f"工具组合: {combo}",
            context=user_msg[:80], timestamp=now, urgency=0.0,
            sender_id=sid,
        ))

    # --- user_need: 用户隐含需求 ---
    for kw in _NEED_KEYWORDS:
        if kw in user_msg:
            signals.append(Signal(
                type="user_need", source="realtime",
                detail=f"用户需求暗示: {kw}",
                context=user_msg[:100], timestamp=now, urgency=0.1,
                sender_id=sid,
            ))
            break

    # --- urgent: 连续 2 轮 error 或用户否定词 ---
    for kw in _NEGATIVE_KEYWORDS:
        if kw in user_msg:
            signals.append(Signal(
                type="urgent", source="realtime",
                detail=f"用户否定: {kw}",
                context=user_msg[:100], timestamp=now, urgency=0.9,
                sender_id=sid,
            ))
            break

    # 连续 error 检测：最近 1 条也是 error
    if has_error and recent_signals:
        last = recent_signals[-1] if recent_signals else {}
        if last.get("type") == "error":
            signals.append(Signal(
                type="urgent", source="realtime",
                detail="连续 2 轮 error",
                context=f"上轮: {last.get('detail', '')[:50]}",
                timestamp=now, urgency=0.85,
                sender_id=sid,
            ))

    # --- pattern: 近 5 条信号中同类型 >= 4 条（行为重复） ---
    if len(recent_signals) >= 5:
        from collections import Counter
        last_5_types = [s.get("type", "") for s in recent_signals[-5:]]
        most_common_type, most_common_count = Counter(last_5_types).most_common(1)[0]
        if most_common_count >= 4 and most_common_type not in ("urgent", ""):
            signals.append(Signal(
                type="pattern", source="realtime",
                detail=f"行为模式: 近 5 轮信号 {most_common_count}/{5} 为 {most_common_type}",
                context=f"重复信号类型: {most_common_type}",
                timestamp=now, urgency=0.1,
                sender_id=sid,
            ))

    return signals


def detect_stagnation(recent_signals: list[dict]) -> Signal | None:
    """
    每日检测：近 20 条信号中 success 占比 < 5% 且有 >= 3 条 error/user_need -> stagnation。
    由 evolve_daily() 调用，补充实时信号无法覆盖的长周期趋势。
    """
    if len(recent_signals) < 10:
        return None

    recent = recent_signals[-20:]
    success_count = sum(1 for s in recent if s.get("type") == "success")
    trouble_count = sum(1 for s in recent if s.get("type") in ("error", "user_need"))

    success_ratio = success_count / len(recent)
    if success_ratio < 0.05 and trouble_count >= 3:
        return Signal(
            type="stagnation", source="daily_analysis",
            detail=f"停滞: 近 {len(recent)} 条信号中 success {success_count} 条({success_ratio:.0%}), 问题 {trouble_count} 条",
            context="每日趋势分析",
            timestamp=datetime.now().isoformat(), urgency=0.3,
        )
    return None


def build_depth_context(
    recent_signals: list[dict],
    recent_events: list[dict],
    matched_gene: dict | None = None,
) -> str:
    """
    构建深度上下文摘要，注入自省 prompt。
    不独立调用 LLM，由 engine.py 合并到一次自省调用中。
    """
    parts: list[str] = []

    # 信号统计
    if recent_signals:
        from collections import Counter
        type_counts = Counter(s.get("type", "unknown") for s in recent_signals[-20:])
        stats = ", ".join(f"{t}: {c}次" for t, c in type_counts.most_common())
        parts.append(f"近期信号统计（最近20条）: {stats}")

    # 最近 3 条进化事件摘要
    if recent_events:
        parts.append("近期进化事件:")
        for evt in recent_events[-3:]:
            outcome = evt.get("outcome", "pending")
            gene_id = evt.get("gene_id", "unknown")
            action = (evt.get("action_taken") or "")[:60]
            parts.append(f"  - [{outcome}] gene={gene_id}: {action}")

    # 匹配 Gene 的引导
    if matched_gene:
        tpl = matched_gene.get("prompt_template", "")
        if tpl:
            parts.append(f"当前匹配 Gene [{matched_gene.get('id', '')}] 的引导: {tpl}")

    return "\n".join(parts) if parts else ""
