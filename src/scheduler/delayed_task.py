"""
延迟任务管理器：后台探索 + 定时提醒。

两种模式：
1. explore — 委托统一 SubAgent 引擎执行后台研究，到期后推送报告
2. reminder — Bot sleep 指定时长，到期后生成提醒并推送

explore 模式的实际研究逻辑由 sub_agent_engine.py 提供（拥有完整 Agent 循环和动态工具集）。
纯内存管理，重启后丢失（短生命周期任务不需要持久化）。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Callable, Awaitable

from src.utils.logger import logger

# ── 约束常量 ──

MIN_DELAY_MINUTES = 1
MAX_DELAY_MINUTES = 120
MAX_ACTIVE_TASKS_PER_USER = 3


class TaskMode(str, Enum):
    """任务模式"""
    EXPLORE = "explore"     # 持续研究，到期推送报告
    REMINDER = "reminder"   # sleep 后唤醒推送提醒


@dataclass
class DelayedTask:
    """延迟任务记录"""
    task_id: str
    mode: TaskMode
    description: str          # 探索方向 / 提醒内容
    duration_minutes: int
    chat_id: str
    sender_id: str
    status: str = "running"   # running / completed / failed / cancelled
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    result: str = ""


class DelayedTaskManager:
    """
    延迟任务管理器。
    管理后台探索任务和延迟提醒的生命周期：创建 → 执行 → 回调通知。
    """

    def __init__(self) -> None:
        self._running_tasks: dict[str, asyncio.Task] = {}
        self._task_records: dict[str, DelayedTask] = {}
        # 回调签名：(chat_id, title, content, color) → bot.send_card
        self._result_callback: Callable[
            [str, str, str, str], Awaitable[None]
        ] | None = None

    def set_result_callback(
        self, callback: Callable[[str, str, str, str], Awaitable[None]],
    ) -> None:
        """设置结果回调（对应 bot.send_card 签名）"""
        self._result_callback = callback

    def _user_active_count(self, sender_id: str) -> int:
        """统计某用户当前运行中的任务数"""
        return sum(
            1 for t in self._task_records.values()
            if t.sender_id == sender_id and t.status == "running"
        )

    # ──────────────────────────────────────────────
    # 创建任务（统一入口）
    # ──────────────────────────────────────────────

    async def create_task(
        self,
        mode: TaskMode,
        description: str,
        duration_minutes: int,
        chat_id: str,
        sender_id: str,
    ) -> str:
        """
        创建延迟任务。返回确认信息给 Agent 显示。

        Args:
            mode: 任务模式（explore / reminder）
            description: 探索方向或提醒内容
            duration_minutes: 延迟时长（分钟）
            chat_id: 推送目标会话 ID
            sender_id: 发起用户 ID
        """
        # 参数校验：clamp 到合法范围
        duration_minutes = max(MIN_DELAY_MINUTES, min(MAX_DELAY_MINUTES, duration_minutes))

        # 用户并发限制
        active = self._user_active_count(sender_id)
        if active >= MAX_ACTIVE_TASKS_PER_USER:
            return (
                f"你已有 {active} 个任务在运行中（上限 {MAX_ACTIVE_TASKS_PER_USER} 个），"
                "请等现有任务完成后再创建新任务。"
            )

        task_id = str(uuid.uuid4())[:8]
        record = DelayedTask(
            task_id=task_id,
            mode=mode,
            description=description,
            duration_minutes=duration_minutes,
            chat_id=chat_id,
            sender_id=sender_id,
        )
        self._task_records[task_id] = record

        # 根据模式选择执行器
        if mode == TaskMode.EXPLORE:
            coro = self._run_exploration(record)
        else:
            coro = self._run_reminder(record)

        bg_task = asyncio.create_task(coro)
        self._running_tasks[task_id] = bg_task
        # 完成后自动清理 asyncio.Task 引用
        bg_task.add_done_callback(lambda _: self._running_tasks.pop(task_id, None))

        mode_label = "后台探索" if mode == TaskMode.EXPLORE else "定时提醒"
        logger.info(
            f"延迟任务已创建 [{task_id}] {mode_label}: "
            f"{description[:30]}... ({duration_minutes}分钟)"
        )

        if mode == TaskMode.EXPLORE:
            return (
                f"收到！我会花 {duration_minutes} 分钟在后台自主探索「{description[:30]}」，"
                f"探索完成后会主动推送研究报告给你。(任务ID: {task_id})"
            )
        return (
            f"好的，{duration_minutes} 分钟后我会回来提醒你：「{description[:30]}」"
            f"(任务ID: {task_id})"
        )

    async def cancel_task(self, task_id: str, sender_id: str) -> str:
        """取消一个运行中的任务"""
        record = self._task_records.get(task_id)
        if not record:
            return f"任务 {task_id} 不存在"
        if record.sender_id != sender_id:
            return "只能取消自己的任务"
        if record.status != "running":
            return f"任务已结束（状态: {record.status}）"

        bg_task = self._running_tasks.get(task_id)
        if bg_task and not bg_task.done():
            bg_task.cancel()
        record.status = "cancelled"
        return f"任务「{record.description[:20]}」已取消"

    # ──────────────────────────────────────────────
    # 探索模式（委托统一 SubAgent 引擎）
    # ──────────────────────────────────────────────

    async def _run_exploration(self, task: DelayedTask) -> None:
        """后台探索 — 委托统一 SubAgent 引擎（拥有完整 Agent 循环和动态工具集）"""
        logger.info(f"探索任务 [{task.task_id}] 开始: {task.description}")

        try:
            from src.agent.sub_agent_engine import sub_agent_engine
            report = await sub_agent_engine.run_sync(
                topic=task.description,
                label=task.description[:25],
                chat_id=task.chat_id,
                sender_id=task.sender_id,
                task_category="explore",
                deadline_minutes=task.duration_minutes,
            )

            task.status = "completed"
            task.result = report

            if self._result_callback and task.chat_id:
                await self._result_callback(
                    task.chat_id,
                    f"探索报告：{task.description[:25]}",
                    report,
                    "green",
                )
            logger.info(f"探索任务 [{task.task_id}] 完成，报告长度: {len(report)}")

        except asyncio.CancelledError:
            task.status = "cancelled"
            logger.info(f"探索任务 [{task.task_id}] 被取消")
        except Exception as e:
            task.status = "failed"
            task.result = f"探索失败: {e}"
            logger.error(f"探索任务 [{task.task_id}] 异常: {e}")
            if self._result_callback and task.chat_id:
                try:
                    await self._result_callback(
                        task.chat_id,
                        "探索任务异常",
                        f"「{task.description[:25]}」的探索遇到了问题: {e}",
                        "red",
                    )
                except Exception:
                    pass

    # ──────────────────────────────────────────────
    # 提醒模式
    # ──────────────────────────────────────────────

    async def _run_reminder(self, task: DelayedTask) -> None:
        """延迟提醒模式：sleep 指定时长后生成提醒并推送"""
        logger.info(f"提醒任务 [{task.task_id}] 开始: {task.duration_minutes} 分钟后提醒")

        try:
            await asyncio.sleep(task.duration_minutes * 60)
            message = await self._generate_reminder_message(task)

            task.status = "completed"
            task.result = message

            if self._result_callback and task.chat_id:
                await self._result_callback(
                    task.chat_id, "定时提醒", message, "orange",
                )
            logger.info(f"提醒任务 [{task.task_id}] 已触发")

        except asyncio.CancelledError:
            task.status = "cancelled"
            logger.info(f"提醒任务 [{task.task_id}] 被取消")
        except Exception as e:
            task.status = "failed"
            logger.error(f"提醒任务 [{task.task_id}] 异常: {e}")

    async def _generate_reminder_message(self, task: DelayedTask) -> str:
        """用 LLM 生成自然的提醒消息（融入 Bot 人格）"""
        from src.config import get_async_llm_client, llm_config
        from src.utils.rate_limit import llm_call_with_semaphore

        client = get_async_llm_client(llm_config.aux_model)
        try:
            response = await llm_call_with_semaphore(
                client.chat.completions.create,
                model=llm_config.aux_model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是小红书运营陪伴 Bot（人设见 soul/persona.md）。\n"
                            "用户之前让你在一段时间后提醒他/她。现在时间到了。\n"
                            "请生成一条自然、温暖的提醒消息（2-3 句话）。\n"
                            "根据提醒内容决定语气：如果是运营相关的，可以附带一个小建议。"
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"提醒内容: {task.description}\n"
                            f"设定时长: {task.duration_minutes} 分钟前设置\n"
                            f"现在时间: {datetime.now().strftime('%H:%M')}"
                        ),
                    },
                ],
                max_tokens=200,
                temperature=0.7,
            )
            result = (response.choices[0].message.content or "").strip()
            return result or f"时间到啦！提醒你：{task.description}"
        except Exception:
            # LLM 失败时用兜底文案
            return f"时间到啦！提醒你：{task.description}"


# 全局单例
delayed_task_manager = DelayedTaskManager()
