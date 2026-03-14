"""
内心独白引擎
在 Agent 主调用前，用轻量 LLM 生成 2-4 句内心想法，并建议心理模式。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING


from src.config import llm_config
from src.mind.mental_mode import apply_mode
from src.mind.soul_config import get_valid_mode_ids, get_inner_voice_style
from src.mind.state import get_emotion, get_goals, get_mode
from src.utils.logger import logger

if TYPE_CHECKING:
    from src.pipeline import ChatContext


async def generate_inner_voice(ctx: "ChatContext") -> None:
    """
    生成内心独白。读取当前情绪/模式/目标，调用 mind_model 生成思维与模式建议，
    写入 ctx.inner_thoughts，并应用 suggested_mode。
    """
    emotion = get_emotion()
    mode = get_mode()
    goals = get_goals()

    # 近期目标摘要（供 LLM 参考）
    short_term = goals.get("short_term") or []
    long_term = goals.get("long_term") or []
    goals_desc = ""
    if short_term:
        goals_desc += "短期目标：" + "；".join(
            g.get("content", "") for g in short_term[:3] if isinstance(g, dict)
        ) + "\n"
    if long_term:
        goals_desc += "长期目标：" + "；".join(
            g.get("content", "") for g in long_term[:2] if isinstance(g, dict)
        )

    user_msg = (ctx.user_message or "").strip()[:500]
    if not user_msg and not ctx.images:
        return

    # 最近上下文摘要（若有）
    recent = ""
    if ctx.context_parts:
        episodic = ctx.context_parts.get("episodic", "")
        if episodic:
            recent = episodic[:400] + "..." if len(episodic) > 400 else episodic

    # 动态读取模式列表和独白风格
    valid_modes = get_valid_mode_ids()
    voice_style = get_inner_voice_style()

    system = (
        "你是 Bot 的内心声音（人设见 soul/persona.md）。根据当前状态和用户消息，"
        "生成 2-4 句内心想法（第一人称，口语化），并建议本轮对话应采用的心理模式。\n"
        "内心想法不要直接复述用户的话，而是：对用户意图的解读、自己的感受、想如何回应、或与当前目标的关系。\n"
        f"思考风格：{voice_style}\n"
        "输出严格为以下 JSON，不要其他文字：\n"
        '{"thoughts": "内心想法，2-4句，中文", "suggested_mode": "模式id", "emotion_shift": "up或down或stable"}'
    )

    user_content = (
        f"当前情绪：{emotion.get('primary', 'curious')}（强度 {emotion.get('intensity', 0.6)}）\n"
        f"当前心理模式：{mode.get('current', 'exploratory')}\n"
    )
    if goals_desc:
        user_content += f"{goals_desc}\n"
    if recent:
        user_content += f"近期对话摘要：\n{recent}\n"
    user_content += f"用户本条消息：{user_msg}"
    if ctx.images:
        user_content += f"\n（用户附带 {len(ctx.images)} 张图片）"

    mode_options = " / ".join(sorted(valid_modes))
    user_content += f"\n\nsuggested_mode 必须从以下选一个：{mode_options}"

    text = ""
    try:
        from src.config import get_async_llm_client
        from src.utils.rate_limit import retry_with_backoff

        client = get_async_llm_client(llm_config.mind_model)
        resp = await retry_with_backoff(
            client.chat.completions.create,
            model=llm_config.mind_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            max_tokens=400,
            temperature=0.5,
            max_retries=2,
            base_delay=2.0,
        )
        text = (resp.choices[0].message.content or "").strip()
        if not text:
            return

        from src.utils.json_repair import extract_json_from_llm
        data = extract_json_from_llm(text)
        if not data or not isinstance(data, dict):
            return

        # LLM 可能返回 list 而非 str（如 ["想法1", "想法2"]），需类型保护
        raw_thoughts = data.get("thoughts") or ""
        if isinstance(raw_thoughts, list):
            raw_thoughts = "；".join(str(t) for t in raw_thoughts)
        thoughts = str(raw_thoughts).strip()
        if thoughts:
            ctx.inner_thoughts = thoughts
            logger.debug(f"内心独白: {thoughts[:60]}...")

        raw_mode = data.get("suggested_mode") or ""
        if isinstance(raw_mode, list):
            raw_mode = raw_mode[0] if raw_mode else ""
        suggested = str(raw_mode).strip().lower()
        if suggested in valid_modes:
            apply_mode(suggested, reason="内心独白建议")

    except json.JSONDecodeError as e:
        logger.debug(f"内心独白 JSON 解析失败: {e}")
        if text and len(text) < 300:
            ctx.inner_thoughts = text
    except Exception as e:
        logger.warning(f"内心独白生成失败: {e}")
