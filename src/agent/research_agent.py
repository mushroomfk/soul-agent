"""
研究子 Agent（后台异步任务）
借鉴 nanobot SubagentManager 设计。
主 Agent 可以 spawn 一个研究任务，子 Agent 在后台自主搜索、抓取、分析，
完成后将结果通过飞书主动推送给用户，并存档原始材料到 memory/sources/。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, date
from typing import Callable, Awaitable

from src.config import MEMORY_DIR
from src.utils.logger import logger

# 原始研究材料存档目录
SOURCES_DIR = MEMORY_DIR / "sources"


@dataclass
class ResearchTask:
    """研究任务"""
    task_id: str
    topic: str
    label: str
    status: str = "running"  # running / completed / failed
    result: str = ""
    created_at: str = ""

class ResearchAgentManager:
    """
    研究子 Agent 管理器。
    管理后台研究任务的生命周期：创建 → 执行 → 回调通知。
    """

    def __init__(self):
        self._running_tasks: dict[str, asyncio.Task] = {}
        self._task_history: list[ResearchTask] = []
        self._result_callback: Callable[[str, str], Awaitable[None]] | None = None

    def set_result_callback(self, callback: Callable[[str, str], Awaitable[None]]) -> None:
        """
        设置结果回调：当研究完成后调用。
        callback(chat_id: str, result_text: str) -> None
        """
        self._result_callback = callback

    async def spawn(
        self,
        topic: str,
        label: str = "",
        chat_id: str = "",
    ) -> str:
        """
        创建一个后台研究任务。

        Args:
            topic: 研究主题/问题
            label: 任务简短标签（用于显示）
            chat_id: 完成后推送结果的飞书会话 ID

        Returns:
            任务创建状态信息
        """
        task_id = str(uuid.uuid4())[:8]
        display_label = label or (topic[:25] + "..." if len(topic) > 25 else topic)

        task_record = ResearchTask(
            task_id=task_id,
            topic=topic,
            label=display_label,
            created_at=datetime.now().isoformat(),
        )
        self._task_history.append(task_record)

        # 后台启动研究任务
        bg_task = asyncio.create_task(
            self._run_research(task_record, chat_id)
        )
        self._running_tasks[task_id] = bg_task
        bg_task.add_done_callback(lambda _: self._running_tasks.pop(task_id, None))

        logger.info(f"研究子 Agent 已启动 [{task_id}]: {display_label}")
        return f"研究任务已启动：「{display_label}」(ID: {task_id})\n我会在后台进行调研，完成后主动通知你。"

    async def _run_research(self, task: ResearchTask, chat_id: str) -> None:
        """执行研究任务的核心逻辑"""
        logger.info(f"研究子 Agent [{task.task_id}] 开始执行: {task.topic}")

        try:
            result = await self._do_research(task.topic)
            task.status = "completed"
            task.result = result

            logger.info(f"研究子 Agent [{task.task_id}] 完成，结果长度: {len(result)}")

            # 存档原始研究材料（不可变源，即使 AI 总结有误也可溯源）
            self._archive_source(task, result)

            # 通过回调推送结果
            if self._result_callback and chat_id:
                report = (
                    f"📋 **研究报告：{task.label}**\n\n"
                    f"{result}\n\n"
                    f"---\n_后台研究完成，任务 ID: {task.task_id}_"
                )
                await self._result_callback(chat_id, report)

        except Exception as e:
            task.status = "failed"
            task.result = f"研究失败: {e}"
            logger.error(f"研究子 Agent [{task.task_id}] 失败: {e}")

            if self._result_callback and chat_id:
                await self._result_callback(
                    chat_id,
                    f"抱歉，「{task.label}」的研究任务遇到了问题: {e}"
                )

    async def _do_research(self, topic: str) -> str:
        """委托统一 SubAgent 引擎执行研究（工具更丰富、模型可自动选择）"""
        from src.agent.sub_agent_engine import sub_agent_engine
        return await sub_agent_engine.run_sync(
            topic=topic,
            task_category="xhs_research",
        )

    def get_running_count(self) -> int:
        """当前运行中的任务数"""
        return len(self._running_tasks)

    def get_history(self) -> list[ResearchTask]:
        """获取任务历史"""
        return self._task_history[-20:]  # 保留最近 20 条

    @staticmethod
    def _archive_source(task: ResearchTask, result: str) -> None:
        """
        将原始研究材料存档到 memory/sources/（不可变）。
        文件名格式：YYYY-MM-DD_{label}_{task_id}.md
        含 frontmatter 元数据，便于后续 lint 审计和知识重建。
        """
        try:
            from src.utils.frontmatter import build_frontmatter
            from src.utils.safe_io import safe_write_text

            SOURCES_DIR.mkdir(parents=True, exist_ok=True)
            # 用安全文件名
            safe_label = "".join(c if c.isalnum() or c in "-_" else "_" for c in task.label)[:40]
            filename = f"{date.today().isoformat()}_{safe_label}_{task.task_id}.md"

            header = build_frontmatter(
                doc_type="research_source",
                generator="research_agent",
                extra={"topic": task.topic[:80], "task_id": task.task_id},
            )
            content = header + f"# {task.label}\n\n{result}\n"
            safe_write_text(SOURCES_DIR / filename, content)
            logger.debug(f"研究材料已存档: {filename}")
        except Exception as e:
            logger.warning(f"研究材料存档失败: {e}")


# 全局单例
research_manager = ResearchAgentManager()
