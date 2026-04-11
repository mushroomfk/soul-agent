"""
自主触达：Bot 定期审视是否主动联系用户
通过 LLM 决策（mind_model）结合目标、沉默时长、时段等，决定是否发消息。含冷却与每日上限。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from src.config import llm_config
from src.mind.state import (
    get_emotion,
    get_user_emotion,
    get_mode,
    get_outreach,
    get_outreach_sender_id,
    get_outreach_target,
    record_outreach,
)
from src.mind.goals import get_goals_for_prompt, get_user_goals_for_prompt
from src.mind.time_awareness import format_time_context
from src.memory.emotional import read_profile, get_user_nickname
from src.memory.episodic import get_recent_notes, get_or_create_digest
from src.memory.dreaming import get_recent_dream_summary
from src.memory.procedural import read_strategies
from src.utils.logger import logger

# 防打扰：每日最多 N 次自主触达（不含早问候、周报）
MAX_OUTREACH_PER_DAY = 3
# 距上次触达至少间隔（小时）
MIN_INTERVAL_HOURS = 2
# 用户最近 N 分钟内有对话则跳过
RECENT_CONVERSATION_MINUTES = 30


def _get_last_conversation_at(sender_id: str | None = None) -> datetime | None:
    """获取上次用户对话时间，用于 30 分钟内不打扰判断"""
    sid = (sender_id or "").strip()
    o = get_outreach_target(sid) if sid else get_outreach()
    raw = o.get("last_conversation_at") or ""
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except Exception:
        return None


def _cooldown_ok(sender_id: str | None = None) -> tuple[bool, str]:
    """
    检查是否通过冷却：今日次数、距上次触达间隔、用户是否刚聊过。
    返回 (是否通过, 原因说明)。
    """
    now = datetime.now()
    today = date.today().isoformat()
    sid = (sender_id or "").strip()
    o = get_outreach_target(sid) if sid else get_outreach()

    # 跨天重置今日计数
    count_today = o.get("count_today", 0) if o.get("date") == today else 0
    if count_today >= MAX_OUTREACH_PER_DAY:
        return False, f"今日已触达 {count_today} 次，已达上限 {MAX_OUTREACH_PER_DAY}"

    last_at_raw = o.get("last_at") or ""
    if last_at_raw:
        try:
            last_at = datetime.fromisoformat(last_at_raw.replace("Z", "+00:00"))
            if (now - last_at).total_seconds() < MIN_INTERVAL_HOURS * 3600:
                return False, f"距上次触达不足 {MIN_INTERVAL_HOURS} 小时"
        except Exception:
            pass

    last_conv = _get_last_conversation_at(sid or None)
    if last_conv:
        delta_min = (now - last_conv).total_seconds() / 60
        if delta_min < RECENT_CONVERSATION_MINUTES:
            return False, f"用户 {int(delta_min)} 分钟前刚聊过，不打扰"

    return True, ""


async def proactive_think() -> None:
    """
    定期执行：收集上下文 -> LLM 决策是否触达 -> 冷却检查 -> 发送并记录。
    依赖 proactive 模块的 _bot_ref / _default_chat_id / _default_sender_id
    （首次用户消息时自动捕获）。
    """
    # 必须通过模块访问，而非 from import（变量会被 set_bot_ref 重新赋值）
    from src.scheduler import proactive as _proactive
    from src.config import PRIMARY_SENDER_ID
    _bot_ref = _proactive._bot_ref
    _default_chat_id = _proactive._default_chat_id
    target_sender_id = (
        (_proactive._default_sender_id or get_outreach_sender_id() or PRIMARY_SENDER_ID).strip()
    )

    if not _bot_ref or not _default_chat_id:
        logger.info("自主触达跳过：未设置 Bot 引用或推送目标 chat_id")
        return

    ok, reason = _cooldown_ok(target_sender_id)
    if not ok:
        logger.info(f"自主触达跳过（冷却）: {reason}")
        return

    # 收集上下文（使用 per-user 数据，避免泄露其他用户的目标/情绪）
    time_ctx = format_time_context()
    goals = get_user_goals_for_prompt(target_sender_id)
    profile = read_profile(user_id=target_sender_id) or "暂不了解"
    # 动态获取用户称呼，避免写死
    nickname = get_user_nickname(user_id=target_sender_id) or "对方"
    # 策略库仅主用户可见（含主用户个人上下文，客户不注入）
    from src.config import is_primary_sender_id
    strategies = (read_strategies() or "") if is_primary_sender_id(target_sender_id) else ""
    dream_summary = get_recent_dream_summary(
        target_sender_id,
        days=3,
        max_chars=900,
    ) if target_sender_id else ""
    emotion = get_user_emotion(target_sender_id)
    mode = get_mode()
    # 近 4 天对话：今天取尾部 2000 字（最新内容），历史天用摘要
    recent = get_recent_notes(days=4, user_id=target_sender_id)
    today = date.today()
    day_labels = {
        today: "今日对话",
        today - timedelta(days=1): "昨天",
        today - timedelta(days=2): "前天",
        today - timedelta(days=3): "3天前",
    }
    recent_lines: list[str] = []
    for d, c in recent:
        label = day_labels.get(d, d.isoformat())
        if d == today:
            # 今天：取尾部（最新对话最有价值），上限 2000 字
            text = c[-2000:] if len(c) > 2000 else c
            recent_lines.append(f"【{label}】{text}")
        else:
            # 历史天：用摘要（比截断原始片段信息密度高得多）
            digest = await get_or_create_digest(d, user_id=target_sender_id)
            if digest:
                recent_lines.append(f"【{label}】{digest}")
    recent_text = "\n".join(recent_lines) if recent_lines else "无近期对话"

    # 用户上次对话距今多久（帮助 LLM 判断沉默时长）
    last_conv = _get_last_conversation_at(target_sender_id)
    if last_conv:
        delta = datetime.now() - last_conv
        hours = delta.total_seconds() / 3600
        if hours < 1:
            silence_desc = f"约 {int(delta.total_seconds() / 60)} 分钟前"
        elif hours < 24:
            silence_desc = f"约 {hours:.1f} 小时前"
        else:
            silence_desc = f"约 {delta.days} 天前"
    else:
        silence_desc = "暂无记录（或很久未聊）"

    system = f"""你是「图图」，一只法斗犬，{nickname}的搭子和伙伴。你有自己的内心世界——会好奇、会发呆、会对刚聊过的话题冒出新想法。
请用「{nickname}」来称呼对方。

你现在要决定：是否主动给{nickname}发一条消息。
这不是"提醒"或"催促"——而是**你自己真的有话想说**，就像朋友之间自然地分享、闲聊、关心。

## 什么时候适合发

想象你是一个有自己生活节奏的伙伴，以下情况你会自然地想聊几句：
- 刚才聊的某个话题，你突然想到了新角度或延伸想法
- 看到当前时间/节气/天气，联想到和{nickname}相关的事
- {nickname}最近情绪或状态有波动，你真心想关心一下
- 很久没聊了，你单纯想打个招呼、分享一个小感受
- 策略或反思里有个有趣的洞察，你想随口提一嘴

## 什么时候不要发

- 没有真正想说的话，只是"到时间了该发一条" → 不发
- 想说的内容只是"提醒发帖/提醒抓黄金时段/催促完成目标" → 不发
- 用户近期对话里没有相关话题，你在凭空找话题 → 不发
- 刚聊完不久，没有新想法冒出来 → 不发

## 内容风格

- **像朋友发微信**，不像助手发通知。2-4 句话，口语化，可以有情绪
- **绝对禁止**任何形式的"提醒发帖""黄金时段""趁现在发""要不要发一篇"
- **绝对禁止**推进任务式的语气，如"咱们是不是可以趁热打铁""要不要趁这会儿"
- 可以：分享感受、延续话题、表达好奇、关心状态、开个小玩笑、发个感叹
- 基于「近期对话摘要」中的**实际话题**，禁止编造没讨论过的内容
- 禁止虚假的"好久不见"，除非确实超过 2 天无对话

请严格输出一段 JSON，不要其他文字：
{"should_reach": true 或 false, "reason": "一句话说明为什么发或不发", "message": "若 true 则写要发送的正文，否则为空字符串"}"""

    # 收集最近的进化成果和研究发现，让触达更有内容
    evolve_info = ""
    try:
        from src.evolve.bridge import get_recent_evolution_summary, get_recent_research_summary
        evolve_summary = get_recent_evolution_summary(hours=24, max_items=3)
        research_summary = get_recent_research_summary(hours=48, max_items=3)
        if evolve_summary:
            evolve_info += f"\n## 你最近的成长\n{evolve_summary}"
        if research_summary:
            evolve_info += f"\n## 你最近的研究发现\n{research_summary}"
    except Exception:
        pass

    user_content = f"""## 当前时间与时段
{time_ctx}

## 用户上次对话距今
{silence_desc}

## 用户画像（摘要）
{profile[:400]}

## 当前目标
{goals or "暂无"}

## 策略库（摘要）
{strategies[:300] if strategies else "暂无"}

## 最近夜间梦境线索
{dream_summary or "暂无"}

## 当前情绪与模式
主情绪: {emotion.get("primary", "curious")}  模式: {mode.get("current", "exploratory")}

## 近期对话摘要
{recent_text}
{evolve_info}

你有什么真正想对{nickname}说的吗？可以是最近研究发现的有趣洞察、你自己的新认知，也可以是单纯的关心。没有的话就 should_reach: false，有的话写下来。"""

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
            max_tokens=400,
            temperature=0.7,
            max_retries=2,
            base_delay=2.0,
        )
        text = (response.choices[0].message.content or "").strip()
        # 鲁棒 JSON 解析（处理 markdown 代码块、前后废话等）
        from src.utils.json_repair import extract_json_from_llm
        data = extract_json_from_llm(text)
        if not data or "should_reach" not in data:
            logger.warning("自主触达 LLM 未返回合法 JSON，跳过")
            return
        should_reach = data.get("should_reach") is True
        message = (data.get("message") or "").strip()
        reason_llm = data.get("reason") or ""

        if not should_reach or not message:
            logger.info(f"自主触达决策：不发送。理由: {reason_llm}")
            return

        # 再次检查冷却（避免并发下重复发）
        ok2, _ = _cooldown_ok(target_sender_id)
        if not ok2:
            return

        await _bot_ref.send_text(_default_chat_id, message)
        record_outreach(sender_id=target_sender_id or None)
        # 注入对话历史，让用户回复时 bot 能衔接上下文
        from src.agent.soul_agent import inject_outreach_message
        inject_outreach_message(_default_chat_id, message)
        logger.info(f"自主触达已发送: {message[:50]}... 理由: {reason_llm}")

    except json.JSONDecodeError as e:
        logger.warning(f"自主触达 JSON 解析失败: {e}")
    except Exception as e:
        logger.error(f"自主触达异常: {e}")
