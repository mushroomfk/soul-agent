"""
定时自主研究：每天深夜自动选题 + spawn 子 Agent 后台研究。
参考 outreach.py 的 LLM 决策模式：收集上下文 → mind_model 决策 → spawn 引擎。
每天最多 1 次，如果今天已有用户手动触发的研究任务则跳过。
"""

from __future__ import annotations

from datetime import date

from src.config import llm_config
from src.utils.logger import logger

# 每天最多自动研究次数
MAX_AUTO_RESEARCH_PER_DAY = 1

# 自主研究时间预算（分钟）
AUTO_RESEARCH_DURATION_MINUTES = 15

# 记录今日已执行的自主研究次数（纯内存，重启归零）
_auto_research_log: dict[str, int] = {}  # { "2026-02-27": 1 }


def _today_auto_count() -> int:
    """获取今天已执行的自主研究次数"""
    return _auto_research_log.get(date.today().isoformat(), 0)


def _record_auto_research() -> None:
    """记录一次自主研究"""
    today = date.today().isoformat()
    _auto_research_log[today] = _auto_research_log.get(today, 0) + 1
    # 清理 3 天前的记录，防止内存泄漏
    from datetime import timedelta
    cutoff = (date.today() - timedelta(days=3)).isoformat()
    for key in list(_auto_research_log):
        if key < cutoff:
            _auto_research_log.pop(key, None)


def _has_user_research_today() -> bool:
    """检查今天是否有用户手动触发的研究任务（有则跳过自主研究）"""
    try:
        from src.agent.research_agent import research_manager
        today = date.today().isoformat()[:10]
        for task in research_manager.get_history():
            if task.created_at and task.created_at[:10] == today:
                return True
    except Exception:
        pass
    return False


async def auto_research_think() -> None:
    """
    自主研究入口（由定时调度器每天 01:00 调用）。
    流程：前置检查 → 收集上下文 → LLM 选题 → spawn 子 Agent。
    """
    # 前置检查：每日上限
    if _today_auto_count() >= MAX_AUTO_RESEARCH_PER_DAY:
        logger.info("自主研究跳过：今日已达上限")
        return

    # 前置检查：用户今天已手动触发过研究
    if _has_user_research_today():
        logger.info("自主研究跳过：今日已有用户手动触发的研究任务")
        return

    # 前置检查：需要 chat_id 来推送结果
    from src.scheduler import proactive as _proactive
    chat_id = _proactive._default_chat_id
    from src.config import PRIMARY_SENDER_ID
    from src.mind.state import get_outreach_sender_id
    target_sender_id = (
        (_proactive._default_sender_id or get_outreach_sender_id() or PRIMARY_SENDER_ID).strip()
    )
    if not chat_id:
        logger.info("自主研究跳过：未设置推送目标 chat_id")
        return

    # 收集上下文，帮助 LLM 选择有价值的研究主题
    context = await _build_topic_context(target_sender_id)

    # LLM 决策：是否需要研究 + 选题
    decision = await _llm_decide_topic(context)
    if not decision:
        return

    should = decision.get("should_research")
    topic = (decision.get("topic") or "").strip()
    category = (decision.get("category") or "xhs_research").strip()
    reason = decision.get("reason") or ""

    if not should or not topic:
        logger.info(f"自主研究决策：不研究。理由: {reason}")
        return

    # spawn 子 Agent 后台执行
    try:
        from src.agent.sub_agent_engine import sub_agent_engine
        confirm_msg = await sub_agent_engine.spawn(
            topic=topic,
            label=f"自主研究: {topic[:20]}",
            chat_id=chat_id,
            sender_id=target_sender_id,
            task_category=category,
            deadline_minutes=AUTO_RESEARCH_DURATION_MINUTES,
        )
        _record_auto_research()
        logger.info(f"自主研究已启动: {topic[:50]}  类别: {category}  理由: {reason}")

    except Exception as e:
        logger.error(f"自主研究 spawn 失败: {e}")


def _collect_knowledge_gaps() -> str:
    """
    从反模式库和失败进化事件中收集知识盲区，供选题 LLM 参考。
    盲区来源：
    1. anti_patterns.jsonl 中的 gap_topic 字段
    2. events.jsonl 中 outcome=negative 事件的失败描述
    3. 近期信号中 error/user_need 类型的未解决问题
    """
    lines: list[str] = []

    # 来源 1：反模式库中的知识盲区主题
    try:
        from src.evolve.failure_learning import get_gap_topics
        gap_topics = get_gap_topics()
        for topic in gap_topics[:5]:
            lines.append(f"- [知识盲区] {topic}")
    except Exception:
        pass

    # 来源 2：近期 negative 事件的失败描述
    try:
        from src.evolve.genes import load_recent_events
        events = load_recent_events(limit=20)
        for evt in events:
            if evt.get("outcome") == "negative":
                action = (evt.get("action_taken") or "")[:80]
                if action:
                    lines.append(f"- [失败事件] {action}")
    except Exception:
        pass

    # 来源 3：近期 error/user_need 信号
    try:
        from src.evolve.engine import _load_state
        state = _load_state()
        recent_signals = state.get("recent_signals", [])
        for s in recent_signals[-10:]:
            sig_type = s.get("type", "")
            if sig_type in ("error", "user_need"):
                detail = (s.get("detail") or "")[:60]
                if detail:
                    lines.append(f"- [{sig_type}] {detail}")
    except Exception:
        pass

    return "\n".join(lines[:10]) if lines else ""


async def _build_topic_context(sender_id: str) -> str:
    """收集选题所需的上下文：目标 + 用户画像 + 策略库 + 近期对话摘要 + 知识盲区"""
    sid = (sender_id or "").strip()
    if not sid:
        return "暂无上下文信息"

    parts: list[str] = []

    try:
        from src.mind.goals import get_goals_for_prompt
        goals = get_goals_for_prompt()
        if goals:
            parts.append(f"## 当前目标\n{goals}")
    except Exception:
        pass

    try:
        from src.memory.emotional import read_profile
        profile = read_profile(user_id=sid) or ""
        if profile:
            parts.append(f"## 用户画像\n{profile[:400]}")
    except Exception:
        pass

    try:
        from src.memory.procedural import read_strategies
        strategies = read_strategies() or ""
        if strategies:
            parts.append(f"## 策略库摘要\n{strategies[:300]}")
    except Exception:
        pass

    try:
        from src.memory.episodic import get_recent_notes, get_or_create_digest
        recent = get_recent_notes(days=3, user_id=sid)
        today = date.today()
        recent_lines: list[str] = []
        for d, c in recent:
            if d == today:
                text = c[-1000:] if len(c) > 1000 else c
                recent_lines.append(f"【今日】{text}")
            else:
                digest = await get_or_create_digest(d, user_id=sid)
                if digest:
                    delta = (today - d).days
                    recent_lines.append(f"【{delta}天前】{digest}")
        if recent_lines:
            parts.append(f"## 近期对话\n" + "\n".join(recent_lines))
    except Exception:
        pass

    # 知识盲区：从反模式库和失败事件中收集，驱动好奇心选题
    gaps = _collect_knowledge_gaps()
    if gaps:
        parts.append(f"## 知识盲区（Bot 近期暴露的不足）\n{gaps}")

    return "\n\n".join(parts) if parts else "暂无上下文信息"


async def _llm_decide_topic(context: str) -> dict | None:
    """
    调用 mind_model 决策是否需要自主研究，以及选择研究主题和类别。
    返回 {"should_research": bool, "topic": str, "category": str, "reason": str} 或 None。
    """
    system = """你是一个智能研究调度器，服务于小红书运营陪伴 Bot。
现在是深夜自主研究时段，你需要判断是否值得发起一次后台调研，以便明天用户上线时能看到有价值的研究报告。

## 选题原则
1. 优先选择与用户当前目标、赛道直接相关的主题
2. 关注用户近期讨论中未展开的话题或需要数据支撑的方向
3. 主题要具体、可执行（不要过于宏大或泛化）
4. 如果近期对话中没有明确方向，可以基于用户画像中的赛道做趋势调研
5. **好奇心驱动**：如果「知识盲区」部分列出了 Bot 暴露的不足或失败模式，优先选择能弥补这些盲区的研究主题

## 类别选择
- xhs_research: 小红书相关调研（竞品、趋势、爆款分析）
- competitor_analysis: 竞品深度分析
- content_planning: 内容策划支撑调研
- trend_analysis: 行业/赛道趋势分析
- search_research: 通用网络调研
- curiosity_explore: 基于知识盲区的自主探索（补充 Bot 自身能力不足的领域）

## 输出格式
严格输出一段 JSON，不要其他文字：
{"should_research": true/false, "topic": "具体研究主题描述", "category": "类别", "reason": "一句话说明"}

如果上下文信息不足或近期已无新方向，should_research 设为 false。"""

    user_content = f"""## 当前日期
{date.today().isoformat()}

{context}

请判断：是否值得发起一次自主研究？如果是，给出具体的研究主题。"""

    try:
        from src.config import get_async_llm_client
        from src.utils.rate_limit import retry_with_backoff

        client = get_async_llm_client(llm_config.mind_model)
        response = await retry_with_backoff(
            client.chat.completions.create,
            model=llm_config.mind_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            max_tokens=300,
            temperature=0.7,
            max_retries=2,
            base_delay=2.0,
        )
        text = (response.choices[0].message.content or "").strip()

        # 鲁棒 JSON 解析（处理 markdown 代码块、前后废话等）
        from src.utils.json_repair import extract_json_from_llm
        data = extract_json_from_llm(text)

        if not data or "should_research" not in data:
            logger.warning("自主研究 LLM 未返回合法 JSON，跳过")
            return None

        return data

    except Exception as e:
        logger.error(f"自主研究 LLM 决策异常: {e}")
        return None
