"""
入口文件
启动多通道 Bot（飞书 + 微信可并行），通过 Hook Pipeline 连接四层记忆、
成长阶段系统、Reflect 反思引擎与信息采集能力。
"""

import asyncio

from src.agent.soul_agent import run_with_context
from src.agent.research_agent import research_manager
from src.scheduler.delayed_task import delayed_task_manager
from src.channels.feishu import FeishuBot
from src.channels.weixin import WeixinBot
from src.channels.weixin_binding import (
    AccountBoundResult,
    configure_weixin_binding,
    is_weixin_bind_command,
    maybe_handle_weixin_bind_command,
)
from src.owner_bootstrap.commands import (
    is_owner_bootstrap_command,
    maybe_handle_owner_bootstrap_interaction,
)
from src.config import PRIMARY_SENDER_IDS, channel_config, weixin_config
from src.memory.context_provider import ContextRegistry
from src.memory.episodic import EpisodicProvider, append_note
from src.memory.emotional import UserProfileProvider, try_extract_milestone_from_reply, append_milestone
from src.memory.procedural import StrategiesProvider
from src.memory.persona_provider import PersonaProvider
from src.owner_bootstrap.provider import OwnerCognitionProvider
from src.owner_bootstrap.knowledge_provider import OwnerKnowledgeProvider
from src.memory.semantic import SemanticProvider
from src.skills.provider import SkillContextProvider
from src.skills.loader import skill_registry
from src.growth.stage import GrowthStageProvider
from src.mind.mind_provider import GoalsProvider, MindStateProvider
from src.mind.time_awareness import TimeAwarenessProvider
from src.mind.emotion import update_emotion_after_chat
from src.evolve.engine import maybe_evolve_after_chat
from src.scheduler.reflect_scheduler import start_scheduler, stop_scheduler
from src.pipeline import ChatPipeline
from src.utils.logger import logger
from src.utils.rate_limit import message_limiter


def _normalize_command_text(content: str) -> str:
    return " ".join((content or "").strip().lower().split()).strip("。！!，,；;")


def _is_unknown_slash_command(content: str) -> bool:
    normalized = _normalize_command_text(content)
    if not normalized.startswith("/"):
        return False
    return not is_weixin_bind_command(normalized) and not is_owner_bootstrap_command(normalized)


def _create_pipeline() -> ChatPipeline:
    """创建并配置 Pipeline：注册 Context Provider 与钩子"""
    pipeline = ChatPipeline()
    registry = ContextRegistry()

    # 按优先级注册 Context Provider
    # 1. 人设（最高优先级，定义 Bot 身份）
    registry.register(PersonaProvider())
    # 1.5 主用户认知底座（高优先级，主用户判断逻辑先验）
    registry.register(OwnerCognitionProvider())
    # 1.6 主用户知识命中（按问题检索专业知识 chunk）
    registry.register(OwnerKnowledgeProvider())
    # 2. 实时时间感知（当前日期、星期、时段、节日）
    registry.register(TimeAwarenessProvider())
    # 3. 成长阶段（根据互动深度注入不同行为风格）
    registry.register(GrowthStageProvider())
    # 4. 心智状态（情绪 + 心理模式）
    registry.register(MindStateProvider())
    # 5. 目标系统
    registry.register(GoalsProvider())
    # 6. 用户画像与情感记忆
    registry.register(UserProfileProvider())
    # 7. 策略库（程序记忆，含反思引擎产出的洞察）
    registry.register(StrategiesProvider())
    # 8. 进化桥接（最近的进化成果和研究发现，让 Bot 感知自身成长）
    from src.evolve.bridge import EvolutionBridgeProvider
    registry.register(EvolutionBridgeProvider())
    # 9. 技能系统（L0 索引始终注入，L1 按需加载）
    registry.register(SkillContextProvider(skill_registry))
    # 10. 近期对话摘要（情景记忆）
    registry.register(EpisodicProvider())
    # 11. 语义记忆（向量检索相关记忆）
    registry.register(SemanticProvider())

    async def build_context_hook(ctx):
        await registry.build_context(ctx)

    pipeline.on_build_context(build_context_hook)
    pipeline.set_agent_runner(run_with_context)

    async def after_chat_write_episodic(ctx):
        """after_chat：情景记忆摘要（按 chat_type 分流到个人/群目录）"""
        if not ctx.reply:
            return
        # 尽量多保留对话信息：用户消息 300 字符 + 助手回复 200 字符
        user_part = ctx.user_message[:300]
        reply_part = ctx.reply[:200]
        suffix_u = "…" if len(ctx.user_message) > 300 else ""
        suffix_r = "…" if len(ctx.reply) > 200 else ""
        tag = "[视频] " if getattr(ctx, "videos", None) else "[图] " if ctx.images else ""

        chat_type = getattr(ctx, "chat_type", "p2p")

        if chat_type == "group":
            # 群聊：写入群记忆（按 chat_id 隔离），带发言人 ID 标记
            summary = f"[{ctx.sender_id[:8]}] {tag}{user_part}{suffix_u} | Bot: {reply_part}{suffix_r}"
            from src.memory.episodic import append_group_note
            append_group_note(summary, chat_id=ctx.chat_id)
            # 群聊也存语义记忆（公共知识，向量检索用）
            from src.memory.semantic import semantic_memory
            await semantic_memory.remember(
                f"群聊讨论: {user_part}{suffix_u} | Bot 回复: {reply_part}{suffix_r}",
                user_id=f"group_{ctx.chat_id}",
            )
            # 群聊不检测里程碑、不更新个人画像（公开讨论不应污染私人画像）
        else:
            # 私聊：保持现有逻辑不变
            summary = f"用户: {tag}{user_part}{suffix_u} | 助手: {reply_part}{suffix_r}"
            append_note(summary, user_id=ctx.sender_id)
            # 检测助手是否提及用户里程碑（如粉丝破千、首个爆款），若有则主动写入 MEMORY.md
            milestone = try_extract_milestone_from_reply(ctx.reply)
            if milestone:
                append_milestone(milestone, user_id=ctx.sender_id)

    pipeline.on_after_chat(after_chat_write_episodic)

    # 自主记忆：私聊场景每 3 条消息用 LLM 判断是否有值得长期记住的信息
    from src.memory.auto_remember import auto_remember_after_chat
    pipeline.on_after_chat(auto_remember_after_chat)

    pipeline.on_after_chat(update_emotion_after_chat)
    # 自主进化钩子：在情绪更新之后，利用最新情绪做自省决策
    pipeline.on_after_chat(maybe_evolve_after_chat)
    return pipeline


# 单例 Pipeline，启动时创建
_pipeline: ChatPipeline | None = None


def get_pipeline() -> ChatPipeline:
    global _pipeline
    if _pipeline is None:
        _pipeline = _create_pipeline()
    return _pipeline


class MultiChannelBot:
    """
    通道路由发送器：
    - 被动消息：各通道各自处理回包；
    - 主动消息（定时推送、研究报告、登录截图）：按 chat_id 路由到对应通道。
    """

    def __init__(self):
        self._bots: dict[str, object] = {}
        self._chat_to_channel: dict[str, str] = {}
        self._fallback_channel: str | None = None

    def register(self, channel: str, bot: object):
        self._bots[channel] = bot
        if self._fallback_channel is None:
            self._fallback_channel = channel

    def bind_chat(self, chat_id: str, channel: str):
        if chat_id and channel in self._bots:
            self._chat_to_channel[chat_id] = channel

    def _infer_channel(self, chat_id: str) -> str | None:
        if not chat_id:
            return None
        # 微信多账号 chat_id: wx:<account_id>:<user_id>
        if chat_id.startswith("wx:"):
            parts = chat_id.split(":", 2)
            if len(parts) == 3:
                key = f"weixin:{parts[1]}"
                if key in self._bots:
                    return key
        # 微信 user_id 形如 xxx@im.wechat（兼容旧 chat_id）
        if chat_id.endswith("@im.wechat"):
            candidates = [
                key for key in self._bots.keys()
                if key.startswith("weixin:") or key == "weixin"
            ]
            if len(candidates) == 1:
                return candidates[0]
            if len(candidates) > 1:
                logger.warning(
                    f"微信 chat_id 未带账号前缀且存在多账号，无法自动路由: {chat_id}"
                )
                return None
        # 飞书 open_id/chat_id 常见前缀
        if (chat_id.startswith("ou_") or chat_id.startswith("oc_")) and "feishu" in self._bots:
            return "feishu"
        return None

    def _pick_bot(self, chat_id: str):
        channel = self._chat_to_channel.get(chat_id) or self._infer_channel(chat_id) or self._fallback_channel
        if not channel:
            return None
        return self._bots.get(channel)

    async def send_text(self, chat_id: str, text: str):
        bot = self._pick_bot(chat_id)
        if not bot:
            logger.warning(f"主动发送失败：未找到可用通道 chat_id={chat_id}")
            return
        await bot.send_text(chat_id, text)

    async def send_image(self, chat_id: str, image_base64: str):
        bot = self._pick_bot(chat_id)
        if not bot:
            logger.warning(f"主动发图失败：未找到可用通道 chat_id={chat_id}")
            return
        if hasattr(bot, "send_image"):
            await bot.send_image(chat_id, image_base64)
        else:
            await bot.send_text(chat_id, "（当前通道暂不支持发图）")

    async def send_card(self, chat_id: str, title: str, content: str, color: str = "blue"):
        bot = self._pick_bot(chat_id)
        if not bot:
            logger.warning(f"主动发卡片失败：未找到可用通道 chat_id={chat_id}")
            return
        if hasattr(bot, "send_card"):
            await bot.send_card(chat_id, title=title, content=content, color=color)
        else:
            await bot.send_text(chat_id, f"【{title}】\n\n{content}")


async def handle_message(
    sender_id: str,
    chat_id: str,
    content: str,
    msg_type: str,
    images: list[str] | None = None,
    videos: list[str] | None = None,
    chat_type: str = "p2p",
) -> dict:
    """
    消息处理：通过 Pipeline 执行 before_chat -> build_context -> agent_run -> after_chat。
    返回 {"text": str, "images": list[str]}，支持文本 + 图片 + 视频混合回复。
    """
    if msg_type not in ("text", "image", "post", "media"):
        return {"text": "收到！目前支持文字、图片和视频消息，文件能力正在成长中～", "images": []}

    # 首次收到私聊消息时自动捕获 chat_id，供主动推送（早问候、周报、自主触达）使用
    # 群消息不捕获，避免主动推送发到群里
    if chat_type == "p2p":
        from src.scheduler.proactive import set_default_chat_id
        set_default_chat_id(chat_id, sender_id=sender_id)

    command_result = await maybe_handle_weixin_bind_command(
        sender_id=sender_id,
        chat_id=chat_id,
        content=content,
        chat_type=chat_type,
    )
    if command_result is not None:
        return command_result

    owner_result = await maybe_handle_owner_bootstrap_interaction(
        sender_id=sender_id,
        chat_id=chat_id,
        content=content,
        chat_type=chat_type,
        msg_type=msg_type,
        images=images or [],
    )
    if owner_result is not None:
        return owner_result

    if _is_unknown_slash_command(content):
        return {
            "text": (
                "未识别命令。\n"
                "当前可用命令：`/wx-bind`、`/weixin-bind`、`/wx-login`。\n"
                "如果你只是想正常聊天，不要以 `/` 开头。"
            ),
            "images": [],
        }

    # 速率限制：每分钟最多 15 条消息
    if not message_limiter.is_allowed(sender_id):
        wait = message_limiter.wait_time(sender_id)
        return {"text": f"你发消息太快啦，休息 {int(wait)} 秒再聊～", "images": []}

    try:
        pipeline = get_pipeline()
        reply = await pipeline.run(
            user_message=content,
            sender_id=sender_id,
            chat_id=chat_id,
            msg_type=msg_type,
            chat_type=chat_type,
            images=images or [],
            videos=videos or [],
        )
        # 记录本次对话时间，供自主触达「30 分钟内不打扰」判断
        from src.mind.state import set_last_conversation_at
        set_last_conversation_at(sender_id=sender_id, chat_id=chat_id)
        return reply
    except Exception as e:
        logger.error(f"Pipeline 处理异常: {e}")
        return {"text": "抱歉，我的大脑短路了一下，请再跟我说一次吧～", "images": []}


async def _warmup_digests() -> None:
    """启动时后台补生成缺失的日摘要缓存（跳过今天，今天用原始笔记）"""
    from datetime import date, timedelta
    from src.config import list_user_ids
    from src.memory.episodic import get_or_create_digest

    try:
        user_ids = list_user_ids()
        for uid in user_ids:
            for i in range(1, 7):
                d = date.today() - timedelta(days=i)
                await get_or_create_digest(d, user_id=uid)
        logger.info(f"日摘要缓存预热完成（{len(user_ids)} 用户 × 6 天）")
    except Exception as e:
        logger.warning(f"日摘要缓存预热异常（不影响正常使用）: {e}")


async def main():
    """主函数：启动飞书 Bot + 反思调度器"""
    logger.info("=" * 50)
    logger.info("小红书运营陪伴 Bot (Soul Edition) 启动中...")
    logger.info("=" * 50)

    # 预初始化 Pipeline（含成长阶段检测）
    get_pipeline()

    # 启动反思调度器（日反思 23:30 + 周反思 周日 23:50 + 心跳巡检 每 30min）
    start_scheduler()

    # systemd 集成：通知 ready + 启动看门狗心跳
    from src.utils.systemd import sd_notify, is_systemd, watchdog_loop
    sd_notify("READY=1")
    if is_systemd():
        asyncio.create_task(watchdog_loop(50))
        logger.info("systemd watchdog 已启动（每 50 秒心跳，WatchdogSec=120s）")

    enabled_channels = channel_config.enabled_channels
    logger.info(f"已启用通道: {', '.join(enabled_channels)}")

    router_bot = MultiChannelBot()
    channel_bots: dict[str, object] = {}
    start_tasks: dict[str, asyncio.Task] = {}

    def _start_channel_task(channel_name: str, bot: object) -> None:
        task = asyncio.create_task(bot.start(), name=f"channel-{channel_name}")
        start_tasks[channel_name] = task

        def _on_done(done_task: asyncio.Task, name: str = channel_name):
            if done_task.cancelled():
                return
            try:
                done_task.result()
            except Exception as e:
                logger.error(f"{name} 通道任务异常退出: {e}")

        task.add_done_callback(_on_done)

    if "feishu" in enabled_channels:
        feishu_bot = FeishuBot()
        router_bot.register("feishu", feishu_bot)
        channel_bots["feishu"] = feishu_bot

    if "weixin" in enabled_channels:
        configured = weixin_config.configured_account_ids
        auto_discovered = WeixinBot.discover_account_ids(weixin_config.state_dir)
        account_ids = configured or auto_discovered

        if not account_ids:
            # 兜底：保留旧行为，WeixinBot 内部再尝试加载默认账号并给出错误日志
            weixin_bot = WeixinBot()
            router_bot.register("weixin", weixin_bot)
            channel_bots["weixin"] = weixin_bot
        else:
            for aid in account_ids:
                channel_key = f"weixin:{aid}"
                weixin_bot = WeixinBot(account_id=aid)
                router_bot.register(channel_key, weixin_bot)
                channel_bots[channel_key] = weixin_bot
            logger.info(f"微信通道账号数: {len(account_ids)} ({', '.join(account_ids)})")

    if not channel_bots:
        logger.error("未启用任何通道，请检查 BOT_CHANNELS 配置（例如 feishu,weixin）")
        sd_notify("STOPPING=1")
        stop_scheduler()
        return

    def make_handler(channel_name: str):
        async def _handler(
            sender_id: str,
            chat_id: str,
            content: str,
            msg_type: str,
            images: list[str],
            videos: list[str],
            chat_type: str,
        ) -> dict:
            router_bot.bind_chat(chat_id, channel_name)
            return await handle_message(
                sender_id=sender_id,
                chat_id=chat_id,
                content=content,
                msg_type=msg_type,
                images=images,
                videos=videos,
                chat_type=chat_type,
            )

        return _handler

    for channel_name, bot in channel_bots.items():
        bot.on_message(make_handler(channel_name))
        logger.info(f"{channel_name} 通道已就绪")

    async def ensure_weixin_account_online(account_id: str) -> AccountBoundResult:
        channel_key = f"weixin:{account_id}"
        if channel_key in channel_bots:
            note = "该账号已经在线，无需重复加载。"
        else:
            weixin_bot = WeixinBot(account_id=account_id)
            weixin_bot.on_message(make_handler(channel_key))
            router_bot.register(channel_key, weixin_bot)
            channel_bots[channel_key] = weixin_bot
            _start_channel_task(channel_key, weixin_bot)
            logger.info(f"已热加载新的微信账号: {account_id}")
            note = "新账号已热加载，无需重启当前进程。"

        configured_ids = weixin_config.configured_account_ids
        if configured_ids and account_id not in configured_ids:
            note += (
                f"\n注意：你当前 `.env` 固定了 `WEIXIN_ACCOUNT_IDS={','.join(configured_ids)}`，"
                f"下次重启前记得把 `{account_id}` 也加进去，否则重启后不会自动启用。"
            )

        if "weixin" not in channel_config.enabled_channels:
            note += "\n当前实例未开启微信通道；等你启用 `BOT_CHANNELS=feishu,weixin` 并重启后才会收消息。"
            return AccountBoundResult(hot_loaded=False, note=note)

        return AccountBoundResult(hot_loaded=True, note=note)

    # 设置研究子 Agent 的回调：完成后通过路由通道推送结果
    async def research_result_callback(chat_id: str, result_text: str):
        await router_bot.send_card(chat_id, title="研究报告", content=result_text, color="green")

    research_manager.set_result_callback(research_result_callback)
    logger.info("研究子 Agent 已就绪（后台异步研究，完成后按通道路由推送）")

    # 设置延迟任务管理器的回调：探索报告/定时提醒通过路由通道推送
    async def delayed_task_callback(chat_id: str, title: str, content: str, color: str):
        await router_bot.send_card(chat_id, title=title, content=content, color=color)

    delayed_task_manager.set_result_callback(delayed_task_callback)
    logger.info("延迟任务管理器已就绪（后台探索 + 定时提醒，完成后按通道路由推送）")

    # 设置统一子 Agent 引擎的回调：后台研究完成后通过路由通道推送
    from src.agent.sub_agent_engine import sub_agent_engine

    async def sub_agent_callback(chat_id: str, title: str, content: str, color: str):
        await router_bot.send_card(chat_id, title=title, content=content, color=color)

    sub_agent_engine.set_result_callback(sub_agent_callback)
    logger.info("统一子 Agent 引擎已就绪（后台研究完成后按通道路由推送）")

    # 设置人工辅助登录回调：浏览器登录流程中推送截图/文案到当前会话
    from src.capabilities.browser import set_login_callbacks

    async def login_send_image(chat_id: str, image_b64: str):
        await router_bot.send_image(chat_id, image_b64)

    async def login_send_text(chat_id: str, text: str):
        await router_bot.send_text(chat_id, text)

    set_login_callbacks(login_send_image, login_send_text)
    logger.info("人工辅助登录已就绪（扫码登录时截图推送至对应通道）")

    configure_weixin_binding(
        send_text=login_send_text,
        send_image=login_send_image,
        on_account_bound=ensure_weixin_account_online,
    )
    primary_preview = ", ".join(sender_id[:8] + "..." for sender_id in PRIMARY_SENDER_IDS[:3]) or "未配置"
    logger.info(f"微信绑定控制已就绪（主控私聊 {primary_preview} 可用 `/wx-bind` 返回新二维码）")

    # 设置主动问候的 Bot 引用（定时任务需要用来发消息）
    from src.scheduler.proactive import set_bot_ref
    set_bot_ref(router_bot)
    logger.info("主动问候已就绪（工作日 9:00 早问候 + 周一 9:30 周报推送）")

    # 后台预热缺失的日摘要缓存（不阻塞启动，首次聊天时立即可用）
    asyncio.create_task(_warmup_digests())

    for channel_name, bot in channel_bots.items():
        _start_channel_task(channel_name, bot)

    try:
        await asyncio.gather(*start_tasks.values())
    except KeyboardInterrupt:
        logger.info("收到退出信号")
    finally:
        sd_notify("STOPPING=1")
        stop_scheduler()
        for bot in channel_bots.values():
            try:
                await bot.stop()
            except Exception as e:
                logger.warning(f"停止通道失败: {e}")


if __name__ == "__main__":
    asyncio.run(main())
