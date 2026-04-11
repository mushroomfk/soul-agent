"""
主动问候与推送
通过定时任务实现 Bot 的主动行为：
- 每日早问候（工作日 9:00）
- 周报推送（周日反思完成后）
让 Bot 更有"人味"。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from src.config import llm_config, memory_config
from src.growth.stage import get_current_stage_label
from src.memory.emotional import read_profile, get_user_nickname
from src.memory.episodic import get_recent_notes
from src.mind.time_awareness import format_time_context
from src.utils.logger import logger

# 用于存储通道 Bot 实例引用和默认推送目标（按 sender_id + chat_id）
_bot_ref = None
_default_chat_id: str = ""
_default_sender_id: str = ""


def _restore_default_target() -> tuple[str, str]:
    """从持久化状态恢复默认目标，返回 (sender_id, chat_id)。"""
    from src.mind.state import get_outreach_chat_id, get_outreach_sender_id

    sender_id = get_outreach_sender_id().strip()
    if sender_id:
        chat_id = get_outreach_chat_id(sender_id).strip()
        if chat_id:
            return sender_id, chat_id
    chat_id = get_outreach_chat_id().strip()
    return sender_id, chat_id


def set_bot_ref(bot, chat_id: str = "", sender_id: str = "") -> None:
    """设置通道 Bot 引用和默认推送目标。启动时从 mind_state 恢复持久化目标。"""
    global _bot_ref, _default_chat_id, _default_sender_id
    _bot_ref = bot
    if sender_id and sender_id.strip():
        _default_sender_id = sender_id.strip()
    if chat_id and chat_id.strip():
        _default_chat_id = chat_id.strip()

    # Bot 重启后从持久化恢复目标，无需等用户先发消息
    if not _default_chat_id:
        persisted_sender, persisted_chat = _restore_default_target()
        if persisted_chat:
            _default_sender_id = persisted_sender or _default_sender_id
            _default_chat_id = persisted_chat
            logger.info(
                "已从持久化恢复主动推送目标: "
                f"sender={(_default_sender_id or 'unknown')[:20]}... "
                f"chat={_default_chat_id[:20]}..."
            )


def set_default_chat_id(chat_id: str, sender_id: str = "") -> None:
    """收到用户消息时由 main 调用，捕获推送目标并持久化到 mind_state.json。"""
    global _default_chat_id, _default_sender_id
    cid = (chat_id or "").strip()
    sid = (sender_id or "").strip()
    if not cid:
        return

    from src.mind.state import set_outreach_chat_id
    set_outreach_chat_id(cid, sender_id=sid or None)

    first_capture = not _default_chat_id
    _default_chat_id = cid
    if sid:
        _default_sender_id = sid

    if first_capture:
        logger.info(
            "已捕获主动推送目标: "
            f"sender={(_default_sender_id or 'unknown')[:20]}... "
            f"chat={_default_chat_id[:20]}..."
        )


async def daily_greeting() -> None:
    """
    每日早问候：遍历所有有对话记录的活跃用户，每人发送一条个性化问候。
    根据用户画像、近期对话、时间感知（节假日/节气）生成问候语。
    """
    if not _bot_ref:
        logger.debug("主动问候跳过：未设置 Bot 引用")
        return

    try:
        from src.config import get_async_llm_client, list_user_ids
        from src.mind.state import get_outreach_target, get_outreach_chat_id, record_outreach
        from src.utils.rate_limit import retry_with_backoff

        user_ids = list_user_ids()
        if not user_ids:
            logger.debug("主动问候跳过：无用户目录")
            return

        greeted_count = 0
        for uid in user_ids:
            try:
                await _greet_single_user(uid)
                greeted_count += 1
            except Exception as e:
                logger.warning(f"问候用户 {uid[:12]}... 失败: {e}")

        logger.info(f"每日问候完成，已问候 {greeted_count}/{len(user_ids)} 个用户")

    except Exception as e:
        logger.error(f"每日问候失败: {e}")


async def _greet_single_user(sender_id: str) -> None:
    """给单个用户发送个性化早问候"""
    from src.config import get_async_llm_client
    from src.mind.state import get_outreach_target, get_outreach_chat_id, record_outreach
    from src.utils.rate_limit import retry_with_backoff

    # 获取该用户的 chat_id（没有 chat_id 则跳过，说明从未对话过）
    chat_id = get_outreach_chat_id(sender_id)
    if not chat_id:
        return

    # 检查是否有近期对话记录（7 天内无对话的用户不打扰）
    recent = get_recent_notes(days=7, user_id=sender_id)
    if not recent:
        return

    client = get_async_llm_client(llm_config.mem0_model)
    stage = get_current_stage_label()
    profile = read_profile(user_id=sender_id)
    nickname = get_user_nickname(user_id=sender_id) or "对方"
    time_ctx = format_time_context()

    # 近期对话：取 4 天
    recent_4d = get_recent_notes(days=4, user_id=sender_id)
    today = date.today()
    day_labels = {
        today: "今天",
        today - timedelta(days=1): "昨天",
        today - timedelta(days=2): "前天",
        today - timedelta(days=3): "3天前",
    }
    recent_lines = []
    for d, content in recent_4d:
        label = day_labels.get(d, d.isoformat())
        recent_lines.append(f"【{label}】{content[:500]}")
    recent_text = "\n".join(recent_lines) if recent_lines else "近期无对话记录"

    # 上次对话沉默时长
    outreach = get_outreach_target(sender_id)
    raw_last = outreach.get("last_conversation_at") or ""
    if raw_last:
        try:
            last_conv = datetime.fromisoformat(raw_last.replace("Z", "+00:00"))
            delta = datetime.now() - last_conv
            hours = delta.total_seconds() / 3600
            if hours < 1:
                silence_desc = f"约 {int(delta.total_seconds() / 60)} 分钟前"
            elif hours < 24:
                silence_desc = f"约 {hours:.1f} 小时前"
            else:
                silence_desc = f"约 {delta.days} 天前"
        except Exception:
            silence_desc = "时间未知"
    else:
        silence_desc = "暂无记录（首次问候）"

    response = await retry_with_backoff(
        client.chat.completions.create,
        model=llm_config.mem0_model,
        messages=[
            {
                "role": "system",
                "content": (
                    f"你是「图图」，一只法斗犬，{nickname}的搭子和伙伴。\n"
                    f"现在是早上，请给{nickname}发一条简短的早问候（2-3 句话）。\n\n"
                    "要求：\n"
                    "- 自然、温暖，不要太正式\n"
                    "- 基于用户画像了解对方当前状态，结合近期对话自然关联\n"
                    "- 不要用表情符号堆砌\n"
                    "## 内容约束（必须遵守）\n"
                    "- 必须基于「近期对话记录」中的实际话题来打招呼，不要编造你们没聊过的内容\n"
                    "- 根据「上次对话时间」判断语气：如果昨天或今天刚聊过，就延续话题（如'昨天聊的xx有想法了吗'）；不要说'好久没见/好几天没聊'除非确实超过 2 天\n"
                    "- 如果时间上下文中有节假日/节气/特殊日期，可以自然融入问候，结合时间上下文\n"
                    "- 如果近期无对话记录，可以用通用的关怀开场，结合时间上下文"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"## 时间上下文\n{time_ctx}\n\n"
                    f"## 上次对话时间\n{silence_desc}\n\n"
                    f"## 成长阶段\n{stage}\n\n"
                    f"## 用户画像\n{profile[:400] if profile else '暂不了解'}\n\n"
                    f"## 近期对话记录\n{recent_text}"
                ),
            },
        ],
        max_tokens=200,
        temperature=0.7,
    )

    greeting = response.choices[0].message.content or ""
    if greeting.strip():
        await _bot_ref.send_text(chat_id, greeting.strip())
        record_outreach(sender_id=sender_id)
        # 注入对话历史，让用户回复时 bot 能衔接上下文
        from src.agent.soul_agent import inject_outreach_message
        inject_outreach_message(chat_id, greeting.strip())
        logger.info(f"早问候已发送给 {nickname} ({sender_id[:12]}...): {greeting[:40]}...")


async def push_weekly_report() -> None:
    """
    周报推送：遍历所有活跃用户，每人推送自己的周反思报告。
    每个用户只看到自己的周报，不会看到其他人的。
    """
    if not _bot_ref:
        return

    try:
        from src.config import list_user_ids
        from src.mind.state import get_outreach_chat_id

        reflect_dir = memory_config.daily_dir.parent / "reflections"
        if not reflect_dir.exists():
            return

        pushed_count = 0
        for uid in list_user_ids():
            chat_id = get_outreach_chat_id(uid)
            if not chat_id:
                continue

            # 找该用户的最新周反思文件（文件名含 user_id）
            user_files = sorted(reflect_dir.glob(f"*_{uid}_weekly.md"), reverse=True)
            if not user_files:
                # 兼容旧文件名（无 user_id 的通用文件，仅主用户可用）
                from src.config import is_primary_sender_id
                if is_primary_sender_id(uid):
                    user_files = sorted(reflect_dir.glob("*_weekly.md"), reverse=True)
                if not user_files:
                    continue

            content = user_files[0].read_text(encoding="utf-8").strip()
            if not content:
                continue

            try:
                # 优先用卡片发送，降级为纯文本
                if hasattr(_bot_ref, "send_card"):
                    await _bot_ref.send_card(
                        chat_id, title="本周复盘", content=content, color="blue",
                    )
                else:
                    await _bot_ref.send_text(chat_id, f"本周复盘\n\n{content}")
                pushed_count += 1
                logger.info(f"周报已推送给 {uid[:12]}... (chat={chat_id[:20]}...)")
            except Exception as e:
                logger.warning(f"周报推送失败 (user={uid[:12]}...): {e}")

        logger.info(f"周报推送完成，已推送 {pushed_count} 个用户")

    except Exception as e:
        logger.error(f"周报推送失败: {e}")
