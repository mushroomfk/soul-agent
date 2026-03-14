"""
Hook Pipeline 消息处理管道
借鉴 airi 的钩子生命周期，支持 before_chat / build_context / after_chat 三阶段。
ChatContext 贯穿整个管道，供各钩子和 Context Provider 读写。
"""

from dataclasses import dataclass, field
from typing import Awaitable, Callable

from src.utils.logger import logger


@dataclass
class ChatContext:
    """
    贯穿整个管道的上下文对象。
    各阶段钩子和 Context Provider 可读写 context_parts、metadata 等。
    """
    user_message: str
    sender_id: str
    chat_id: str
    msg_type: str
    chat_type: str = "p2p"  # "p2p"（私聊）或 "group"（群聊）
    # 多模态：图片列表（base64 data URI 或 URL）
    images: list[str] = field(default_factory=list)
    # 多模态：视频列表（base64 data URI 或 URL）
    videos: list[str] = field(default_factory=list)
    # Pipeline 各阶段填充
    context_parts: dict[str, str] = field(default_factory=dict)
    system_prompt: str = ""
    reply: str = ""
    # 回复中的图片（base64），用于飞书发送图片消息
    reply_images: list[str] = field(default_factory=list)
    # 内心独白（pre-agent 生成，不展示给用户，仅影响回复）
    inner_thoughts: str = ""
    # 本轮对话中 Agent 调用的工具名称（after_chat 自省用）
    tools_used: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


# 钩子类型：async (ctx: ChatContext) -> None
PipelineHook = Callable[[ChatContext], Awaitable[None]]


class ChatPipeline:
    """
    消息处理管道：按顺序执行 before_chat -> build_context -> agent_run -> after_chat。
    钩子按注册顺序执行。
    """

    def __init__(self):
        self._before_chat: list[PipelineHook] = []
        self._build_context: list[PipelineHook] = []
        self._after_chat: list[PipelineHook] = []
        self._agent_runner: Callable[[ChatContext], Awaitable[None]] | None = None

    def on_before_chat(self, hook: PipelineHook) -> None:
        """注册 before_chat 钩子（在组装 context 之前执行）"""
        self._before_chat.append(hook)

    def on_build_context(self, hook: PipelineHook) -> None:
        """注册 build_context 钩子（负责填充 context_parts / system_prompt）"""
        self._build_context.append(hook)

    def on_after_chat(self, hook: PipelineHook) -> None:
        """注册 after_chat 钩子（在 Agent 回复之后执行，如写情景记忆）"""
        self._after_chat.append(hook)

    def set_agent_runner(self, runner: Callable[[ChatContext], Awaitable[None]]) -> None:
        """设置 Agent 执行器（由 soul_agent 注入）"""
        self._agent_runner = runner

    async def run(
        self,
        user_message: str,
        sender_id: str,
        chat_id: str,
        msg_type: str = "text",
        chat_type: str = "p2p",
        images: list[str] | None = None,
        videos: list[str] | None = None,
    ) -> dict:
        """
        执行完整管道：before_chat -> build_context -> agent_run -> after_chat。
        返回 {"text": str, "images": list[str]}，支持文本 + 图片混合回复。
        """
        ctx = ChatContext(
            user_message=user_message,
            sender_id=sender_id,
            chat_id=chat_id,
            msg_type=msg_type,
            chat_type=chat_type,
            images=images or [],
            videos=videos or [],
        )

        try:
            for hook in self._before_chat:
                await hook(ctx)

            for hook in self._build_context:
                await hook(ctx)

            if self._agent_runner:
                await self._agent_runner(ctx)
            else:
                logger.warning("未设置 agent_runner，跳过 Agent 调用")

            for hook in self._after_chat:
                await hook(ctx)

            return {"text": ctx.reply, "images": ctx.reply_images}
        except Exception as e:
            logger.error(f"Pipeline 执行异常: {e}")
            raise
