"""
群消息智能过滤器
两级过滤：规则快筛 → LLM 轻量决策，决定 Bot 是否回复群消息。
核心原则：群消息默认不回复，只在有明确理由时才回复。
"""

from __future__ import annotations

from collections import deque

from src.utils.logger import logger

# ── 常量 ──────────────────────────────────────────
BOT_NAMES = ("Bot",)  # 修改为你的 Bot 名称
MIN_MESSAGE_LENGTH = 3          # 短于此长度的纯文本默认跳过
GROUP_BUFFER_SIZE = 10          # 每个群缓存最近 N 条消息

# ── 群消息上下文缓存（内存，按 chat_id 隔离）──────────
_group_buffers: dict[str, deque[tuple[str, str]]] = {}


def record_group_message(chat_id: str, sender_id: str, content: str) -> None:
    """
    记录每条群消息到缓存（所有消息都记录，不只是决定回复的）。
    用于第2级 LLM 决策时提供对话上下文。
    """
    if chat_id not in _group_buffers:
        _group_buffers[chat_id] = deque(maxlen=GROUP_BUFFER_SIZE)
    _group_buffers[chat_id].append((sender_id, content))


async def should_reply_in_group(
    chat_id: str,
    sender_id: str,
    content: str,
    is_mentioned: bool,
) -> bool:
    """
    两级过滤主入口，返回 True = 应该回复。

    第1级 - 规则快筛（零成本，毫秒级）：
      - @Bot 或提到 Bot 名字 → True
      - 极短消息（<3字） → False

    第2级 - LLM 决策（aux_model，仅未被规则决定的消息）
    """
    stripped = content.strip()

    # ── 第1级：规则快筛 ──
    if is_mentioned:
        logger.info(f"群消息规则命中: @Bot → 回复")
        return True

    if any(name in stripped.lower() for name in BOT_NAMES):
        logger.info(f"群消息规则命中: 提及Bot名字 → 回复")
        return True

    if len(stripped) < MIN_MESSAGE_LENGTH:
        return False

    # ── 第2级：LLM 轻量决策 ──
    return await _llm_decide(chat_id, content)


async def _llm_decide(chat_id: str, content: str) -> bool:
    """
    用 aux_model 做轻量回复决策。
    复用 outreach.py 的 LLM + JSON 解析 + 容错模式。
    """
    from src.config import llm_config, get_async_llm_client
    from src.utils.rate_limit import retry_with_backoff

    # 构造最近群消息上下文
    buf = _group_buffers.get(chat_id, deque())
    recent = list(buf)[-6:]  # 最近 6 条（含当前这条）
    context_lines = [f"- {sid[:8]}: {msg[:100]}" for sid, msg in recent]
    recent_text = "\n".join(context_lines) if context_lines else "（无历史消息）"

    system = """你是小红书运营陪伴 Bot（人设见 soul/persona.md）。你在一个工作群中。
请判断你是否应该回复最新这条群消息。

**应该回复**：
- 有人讨论你擅长的领域（小红书运营、选题、数据分析、内容策划、封面设计等）
- 有人请求帮助或建议，且你能提供价值
- 话题自然适合你参与

**不应该回复**：
- 纯闲聊、打招呼、表情包、语气词
- 与你专业领域无关的讨论
- 别人之间的私人对话
- 单纯的信息确认（"收到""好的""OK"）
- 你无法提供有价值补充的话题

请严格输出 JSON，不要其他文字：
{"should_reply": true或false, "reason": "一句话理由"}"""

    user_prompt = f"最近群消息：\n{recent_text}\n\n请判断是否回复最新一条。"

    try:
        client = get_async_llm_client(llm_config.json_model)
        response = await retry_with_backoff(
            client.chat.completions.create,
            model=llm_config.json_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=150,
            temperature=0.3,
            max_retries=2,
            base_delay=1.0,
        )
        text = (response.choices[0].message.content or "").strip()

        # 鲁棒 JSON 解析（处理 markdown 代码块等）
        from src.utils.json_repair import extract_json_from_llm
        data = extract_json_from_llm(text)

        if not data or "should_reply" not in data:
            logger.warning("群消息过滤 LLM 未返回合法 JSON，默认不回复")
            return False

        should = data["should_reply"] is True
        reason = data.get("reason", "")
        logger.info(f"群消息 LLM 决策: {'回复' if should else '跳过'} | {reason}")
        return should

    except Exception as e:
        logger.warning(f"群消息过滤 LLM 异常: {e}，默认不回复")
        return False
