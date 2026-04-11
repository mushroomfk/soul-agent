"""
情绪引擎
对话后用轻量 LLM 更新 Bot 的情绪状态。
主力用 json_model（glm-4.7），失败后沿降级链依次尝试 6 个独立 RPM 池模型。
每 2 条消息更新一次。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.config import llm_config
from src.mind.soul_config import get_valid_emotions, get_emotion_definitions
from src.mind.state import get_emotion, get_user_emotion, update_emotion, update_user_emotion
from src.utils.logger import logger

if TYPE_CHECKING:
    from src.pipeline import ChatContext

# 降频控制：每 2 条消息更新一次情绪
_emotion_call_count: int = 0
_EMOTION_EVERY_N: int = 2


async def update_emotion_after_chat(ctx: "ChatContext") -> None:
    """
    after_chat 钩子：根据本轮用户消息与助手回复，推断 Bot当前情绪并更新。
    每 2 条消息触发一次。

    降级链：json_model(glm-4.7) → json_fallback_chain 中 6 个模型依次尝试。
    每个模型走不同 RPM 池，互不干扰，7 个模型全挂的概率极低。
    """
    global _emotion_call_count

    if not ctx.reply or not ctx.user_message:
        return

    # 降频：每 N 条消息才执行一次
    _emotion_call_count += 1
    if _emotion_call_count % _EMOTION_EVERY_N != 0:
        return

    current = get_user_emotion(ctx.sender_id)
    user_msg = (ctx.user_message or "")[:300]
    reply = (ctx.reply or "")[:400]

    # 动态读取情绪定义（含 base_weight）
    emotion_defs = get_emotion_definitions()
    valid_emotions = get_valid_emotions()
    emotion_hint = "、".join(
        f"{e['id']}({e['label']}, 基线权重{e['base_weight']})"
        for e in emotion_defs
    )

    system = (
        "你是 Bot 的情绪评估模块。根据这一轮用户说了什么、Bot 回复了什么，"
        "推断 Bot此刻的主要情绪。base_weight 越高的情绪越容易被触发。\n"
        "输出严格为以下 JSON，不要其他文字：\n"
        '{"primary": "情绪id", "intensity": 0.0-1.0, "secondary": "情绪id"}'
    )
    user_content = (
        f"当前情绪：{current.get('primary', 'curious')}（强度 {current.get('intensity', 0.6)}）\n"
        f"用户说：{user_msg}\n"
        f"Bot 回复：{reply}\n"
        f"可选情绪：{emotion_hint}"
    )

    # 构建完整模型降级链：json_model 在最前，后面跟 fallback chain
    model_chain = [llm_config.json_model] + llm_config.json_fallback_chain

    for i, model in enumerate(model_chain):
        success = await _try_emotion_update(model, system, user_content, valid_emotions, ctx.sender_id)
        if success:
            return
        # 非首个模型失败才打 warning（首个失败在 _try_emotion_update 里已记录）
        if i > 0:
            logger.warning(f"情绪降级第 {i+1} 层 ({model}) 也失败")

    # 所有模型都失败（6 个独立 RPM 池全挂，极端情况）
    logger.error(f"情绪更新：{len(model_chain)} 个模型全部失败，情绪未更新")


async def _try_emotion_update(
    model: str,
    system: str,
    user_content: str,
    valid_emotions: set[str],
    sender_id: str = "",
) -> bool:
    """
    用指定模型尝试情绪更新。

    参数:
        model: 模型名称
        system: 系统提示词
        user_content: 用户内容
        valid_emotions: 合法情绪 ID 集合
        sender_id: 当前对话用户 ID，用于 per-user 情绪隔离

    返回:
        True 表示更新成功，False 表示失败（调用方应尝试下一个模型）
    """
    try:
        from src.config import get_async_llm_client
        from src.utils.rate_limit import retry_with_backoff

        client = get_async_llm_client(model)
        resp = await retry_with_backoff(
            client.chat.completions.create,
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            max_tokens=120,
            temperature=0.3,
            max_retries=1,
            base_delay=1.5,
        )
        text = (resp.choices[0].message.content or "").strip()
        if not text:
            logger.warning(f"情绪更新 {model} 返回空内容")
            return False

        from src.utils.json_repair import extract_json_from_llm
        data = extract_json_from_llm(text)
        if not data or not isinstance(data, dict):
            logger.warning(f"情绪更新 {model} 返回非 JSON: {text[:150]}")
            return False

        primary = (data.get("primary") or "calm").strip().lower()
        secondary = (data.get("secondary") or "calm").strip().lower()
        intensity = max(0.0, min(1.0, float(data.get("intensity", 0.6))))

        if primary not in valid_emotions:
            primary = "calm"
        if secondary not in valid_emotions:
            secondary = "calm"

        update_emotion(primary=primary, intensity=intensity, secondary=secondary)
        # per-user 情绪隔离：同时写入用户专属情绪文件
        if sender_id:
            update_user_emotion(sender_id, primary=primary, intensity=intensity, secondary=secondary)
        # 标记哪个模型成功的（首个模型不需要加"降级"标签）
        tag = "" if model == llm_config.json_model else f"(降级:{model.split('/')[-1]})"
        logger.info(f"情绪已更新{tag}: {primary}({intensity:.1f}), 副: {secondary}")
        return True

    except Exception as e:
        logger.warning(f"情绪更新 {model} 失败: {type(e).__name__}: {str(e)[:80]}")
        return False
