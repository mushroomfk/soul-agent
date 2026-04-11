"""
统一 SubAgent 引擎。

用手动 Agent 循环（while loop + OpenAI tool_calls 解析）替代 research_agent 的 _do_research
和 delayed_task 的 explore 编排。统一提供：
- 工具注册表（6 个底层能力函数）
- 按任务需求动态选择工具子集
- 按任务复杂度自动选择模型
- 时间预算控制（deadline 机制）
- 并发控制（所有 LLM 调用走 Per-Model Semaphore）
- 多模型并发探索（Plan → Dispatch → Aggregate，explore 类任务自动启用）
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Awaitable, Any

from src.utils.logger import logger

# ── 常量 ──

# Agent 循环默认最大迭代轮次
DEFAULT_MAX_ITERATIONS = 15
# 为最终报告预留的秒数（时间预算模式下）
REPORT_RESERVE_SECONDS = 30
# 工具返回结果截断长度
TOOL_RESULT_MAX_CHARS = 5000
# 每用户最大活跃子 Agent 任务数
MAX_ACTIVE_TASKS_PER_USER = 5
# Agent loop 每轮 LLM 调用最小间隔（秒），防止密集请求打满 RPM
AGENT_LOOP_MIN_INTERVAL = 5.0
# 多模型探索最少时间预算（分钟），低于此阈值走单模型路径（拆分+聚合开销不值得）
MULTI_MODEL_MIN_MINUTES = 5
# Aggregate 阶段预留时间（秒）
AGGREGATE_RESERVE_SECONDS = 45
# Plan 阶段最大耗时（秒），超时降级单模型
PLAN_MAX_SECONDS = 20
# 多模型探索子方向数量上限（防止 LLM 返回过多子方向导致 RPM 爆裂）
MAX_SUBTASK_COUNT = 4

# 高复杂度关键词（匹配到则升级到 chat_model）
COMPLEX_KEYWORDS = [
    "深度分析", "系统研究", "完整方案", "策略制定", "全面调研",
    "深入", "综合评估", "详细对比", "in-depth", "comprehensive",
]


def _get_explore_model_pool() -> list[str]:
    """
    获取可用于探索任务的模型池（从 config 读取，每个走独立 RPM 池）。
    返回模型名列表，顺序即优先级：explore_model 在前，其他补充。
    7 个模型覆盖 7 个 RPM 池，多角度并发探索。
    """
    from src.config import llm_config
    candidates = [
        llm_config.explore_model,       # kimi-k2.5：Agent 工具调用强，价格低
        llm_config.mem0_model,           # qwen3-max：中文理解好
        "qwen3-max-preview",             # Qwen 新版，快
        "gemini-3.1-pro-preview",        # Gemini 最新，推理强
        llm_config.json_model,           # glm-4.7：智谱池
        "doubao-seed-2.0-pro",           # 豆包池：多模态强
        llm_config.chat_fallback_model,  # glm-5：中文强+推理
    ]
    seen = set()
    pool = []
    for m in candidates:
        if m and m not in seen:
            seen.add(m)
            pool.append(m)
    return pool

# ── 任务类别 → 默认工具子集映射 ──

CATEGORY_TOOL_MAP: dict[str, list[str]] = {
    "search_research":     ["web_search", "web_fetch"],
    "xhs_research":        ["web_search", "web_fetch", "xhs_search", "xhs_extract"],
    "competitor_analysis":  ["xhs_search", "xhs_extract", "browse_snapshot", "web_search", "web_fetch"],
    "content_planning":    ["web_search", "xhs_search", "remember"],
    "trend_analysis":      ["web_search", "web_fetch", "xhs_search"],
    "explore":             ["web_search", "web_fetch", "xhs_search", "xhs_extract", "remember"],
    "curiosity_explore":   ["web_search", "web_fetch", "xhs_search", "remember"],
}

# ── 子 Agent System Prompt ──

SUB_AGENT_SYSTEM_PROMPT = """你是一个专注的研究助手，负责完成一项具体的调研任务。

## 工作流程
1. **先制定计划**：根据主题和可用时间，拆解为多个子方向，按优先级排列
2. 逐个方向展开搜索，每个方向至少用 2-3 个不同角度的关键词
3. **如果主题与小红书相关**（如竞品分析、热门话题、内容趋势），**必须用 xhs_search 搜索站内内容**
4. 对搜索结果中有价值的链接，用 web_fetch 或 browse_snapshot 获取详细内容
5. 如果有 remember 工具，可以把重要发现存储到长期记忆
6. **所有方向都探索完后**（或收到时间到期提醒后），综合所有信息写出结构化的研究报告

## 时间管理
- 你会被告知可用时间。**请根据时间自主规划深度和广度**：
  - 时间短（≤5 分钟）：聚焦 1-2 个核心方向，快速搜索后汇总
  - 时间中等（5-15 分钟）：拆 3-4 个方向，有余力时深入读原文交叉验证
  - 时间充裕（>15 分钟）：可以拆更多方向、追踪有趣线索、读多篇长文深度分析
- **不要在第一个方向搜完就急着写最终报告**——等探索完所有计划的方向再汇总
- 系统会在过程中告诉你剩余时间，请据此调整节奏
- 系统会在时间快到时提醒你总结

## 输出要求
- 用中文回答
- 报告要有清晰的结构（使用 Markdown 标题）
- 每个关键发现标注信息来源
- **小红书相关调研必须包含站内搜索结果**，不能只引用外部搜索
- 最后给出 2-3 条可执行的建议
- 简洁有力，不要废话

## 注意
- 你无法直接与用户对话，只能完成研究并返回报告
- 如果搜索结果不理想，换个关键词再试
- 优先搜索中文内容
- xhs_search 需要已登录小红书，如果返回"未登录"，在报告中说明并改用其他搜索"""


# ── 工具注册表 ──

# 工具 schema + 执行器。延迟注册（首次使用时填充），避免导入时触发依赖加载。
_TOOL_SCHEMAS: dict[str, dict] = {}
_TOOL_EXECUTORS: dict[str, Callable] = {}
_tools_registered = False


def _register_tools() -> None:
    """延迟注册所有子 Agent 可用的工具（首次调用时执行）"""
    global _tools_registered
    if _tools_registered:
        return
    _tools_registered = True

    # ── web_search ──
    _TOOL_SCHEMAS["web_search"] = {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "搜索网页，返回标题、URL 和摘要。用于获取实时信息和行业数据。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"},
                    "count": {"type": "integer", "description": "结果数量(1-10)", "default": 5},
                },
                "required": ["query"],
            },
        },
    }

    async def _exec_web_search(args: dict) -> str:
        from src.capabilities.web_search import web_search
        return await web_search(args["query"], args.get("count", 5))

    _TOOL_EXECUTORS["web_search"] = _exec_web_search

    # ── web_fetch ──
    _TOOL_SCHEMAS["web_fetch"] = {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "抓取网页并提取干净的文本内容。用于获取搜索结果中有价值的链接详情。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "目标 URL"},
                },
                "required": ["url"],
            },
        },
    }

    async def _exec_web_fetch(args: dict) -> str:
        from src.capabilities.web_fetch import web_fetch
        return await web_fetch(args["url"])

    _TOOL_EXECUTORS["web_fetch"] = _exec_web_fetch

    # ── xhs_search ──
    _TOOL_SCHEMAS["xhs_search"] = {
        "type": "function",
        "function": {
            "name": "xhs_search",
            "description": "搜索小红书站内内容，返回笔记信息。研究与小红书相关的主题时必须使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "搜索关键词，如'山野疗愈'"},
                },
                "required": ["keyword"],
            },
        },
    }

    async def _exec_xhs_search(args: dict) -> str:
        from src.capabilities.xhs import xhs_search
        result = await xhs_search(args["keyword"])
        # xhs_search 返回 dict，取 text 字段
        if isinstance(result, dict):
            return result.get("text", str(result))
        return str(result)

    _TOOL_EXECUTORS["xhs_search"] = _exec_xhs_search

    # ── xhs_extract ──
    _TOOL_SCHEMAS["xhs_extract"] = {
        "type": "function",
        "function": {
            "name": "xhs_extract",
            "description": "提取小红书作品详情（标题、正文、互动数据、评论等）。传入小红书笔记 URL。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "小红书笔记 URL"},
                },
                "required": ["url"],
            },
        },
    }

    async def _exec_xhs_extract(args: dict) -> str:
        from src.capabilities.xhs import xhs_extract
        result = await xhs_extract(args["url"])
        if isinstance(result, dict):
            return result.get("formatted", result.get("message", str(result)))
        return str(result)

    _TOOL_EXECUTORS["xhs_extract"] = _exec_xhs_extract

    # ── browse_snapshot ──
    _TOOL_SCHEMAS["browse_snapshot"] = {
        "type": "function",
        "function": {
            "name": "browse_snapshot",
            "description": "用浏览器加载页面并提取渲染后的内容。适合 JS 渲染的页面（普通页面请用 web_fetch）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "目标 URL"},
                },
                "required": ["url"],
            },
        },
    }

    async def _exec_browse_snapshot(args: dict) -> str:
        from src.capabilities.browser import take_snapshot
        result = await take_snapshot(args["url"])
        if isinstance(result, dict):
            return result.get("text", str(result))
        return str(result)

    _TOOL_EXECUTORS["browse_snapshot"] = _exec_browse_snapshot

    # ── remember ──
    _TOOL_SCHEMAS["remember"] = {
        "type": "function",
        "function": {
            "name": "remember",
            "description": "将重要发现存储到长期语义记忆，供未来对话检索使用。只存真正有价值的信息。",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "要记住的内容"},
                },
                "required": ["text"],
            },
        },
    }

    async def _exec_remember(args: dict, *, sender_id: str = "") -> str:
        from src.memory.semantic import semantic_memory
        await semantic_memory.remember(args["text"], user_id=sender_id or None)
        return "已记住"

    _TOOL_EXECUTORS["remember"] = _exec_remember

    logger.debug(f"SubAgent 工具注册完成: {list(_TOOL_SCHEMAS.keys())}")


# ── 数据结构 ──

@dataclass
class SubAgentTask:
    """子 Agent 任务记录"""
    task_id: str
    topic: str
    label: str
    tool_names: list[str]           # 本次选中的工具名列表
    model: str                      # 选定的 LLM 模型
    max_iterations: int = DEFAULT_MAX_ITERATIONS
    deadline: float | None = None   # 时间预算截止（monotonic 时间戳）
    status: str = "running"         # running / completed / failed / cancelled
    result: str = ""
    chat_id: str = ""
    sender_id: str = ""
    task_category: str = ""         # 任务类别（explore / curiosity_explore 等）
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())


# ── 核心引擎 ──

class SubAgentEngine:
    """
    统一子 Agent 引擎。
    手动 while 循环 + OpenAI tool_calls 解析 + 动态工具子集 + 时间预算控制。
    """

    def __init__(self):
        self._running_tasks: dict[str, asyncio.Task] = {}
        self._task_records: dict[str, SubAgentTask] = {}
        self._result_callback: Callable[
            [str, str, str, str], Awaitable[None]
        ] | None = None

    def set_result_callback(
        self, callback: Callable[[str, str, str, str], Awaitable[None]],
    ) -> None:
        """设置结果推送回调，签名: (chat_id, title, content, color) -> None"""
        self._result_callback = callback

    def _user_active_count(self, sender_id: str) -> int:
        """统计某用户当前运行中的任务数"""
        return sum(
            1 for t in self._task_records.values()
            if t.sender_id == sender_id and t.status == "running"
        )

    # ──────────────────────────────────────────────
    # 公开接口
    # ──────────────────────────────────────────────

    async def spawn(
        self,
        topic: str,
        label: str = "",
        chat_id: str = "",
        sender_id: str = "",
        tool_names: list[str] | None = None,
        task_category: str = "",
        model: str | None = None,
        max_iterations: int = DEFAULT_MAX_ITERATIONS,
        deadline_minutes: float | None = None,
    ) -> str:
        """
        创建后台子 Agent 任务（fire-and-forget）。
        立即返回确认消息，任务在后台执行，完成后通过回调推送结果。

        工具选择优先级：显式 tool_names > task_category 映射 > LLM 自动选择
        模型选择优先级：显式 model > 关键词匹配自动选择
        """
        _register_tools()

        # 用户并发限制
        if sender_id:
            active = self._user_active_count(sender_id)
            if active >= MAX_ACTIVE_TASKS_PER_USER:
                return (
                    f"你已有 {active} 个后台任务在运行中"
                    f"（上限 {MAX_ACTIVE_TASKS_PER_USER} 个），"
                    "请等现有任务完成后再创建。"
                )

        # 选择工具子集
        selected_tools = await self._resolve_tools(tool_names, task_category, topic)
        # 选择模型
        selected_model = model or self._select_model(topic, task_category)

        display_label = label or (topic[:25] + "..." if len(topic) > 25 else topic)
        task_id = str(uuid.uuid4())[:8]

        # 有时间预算时，动态调高 max_iterations（每轮约 15-30 秒，留足余量）
        effective_iterations = max_iterations
        if deadline_minutes and deadline_minutes >= 5:
            estimated = int(deadline_minutes * 60 / 15)
            effective_iterations = max(max_iterations, estimated)

        task = SubAgentTask(
            task_id=task_id,
            topic=topic,
            label=display_label,
            tool_names=selected_tools,
            model=selected_model,
            max_iterations=effective_iterations,
            deadline=(
                time.monotonic() + deadline_minutes * 60
                if deadline_minutes else None
            ),
            chat_id=chat_id,
            sender_id=sender_id,
            task_category=task_category,
        )
        self._task_records[task_id] = task

        # 后台启动
        bg_task = asyncio.create_task(self._run_and_notify(task))
        self._running_tasks[task_id] = bg_task
        bg_task.add_done_callback(
            lambda _: self._running_tasks.pop(task_id, None)
        )

        # 预判是否走多模型路径（实际路由在 _run_and_notify 中根据剩余时间决定）
        use_multi = (
            task_category in ("explore", "curiosity_explore")
            and deadline_minutes
            and deadline_minutes >= MULTI_MODEL_MIN_MINUTES
        )

        logger.info(
            f"SubAgent 引擎启动 [{task_id}]: {display_label} | "
            f"模型={selected_model} | 工具={selected_tools} | "
            f"预计多模型={'是' if use_multi else '否'}"
        )

        time_info = f"（{int(deadline_minutes)} 分钟时间预算）" if deadline_minutes else ""
        mode_info = "多模型并发探索" if use_multi else f"模型: {selected_model}"
        return (
            f"后台研究任务已启动：「{display_label}」{time_info}\n"
            f"使用工具: {', '.join(selected_tools)} | {mode_info}\n"
            f"完成后会主动推送报告。(任务ID: {task_id})"
        )

    async def run_sync(
        self,
        topic: str,
        label: str = "",
        chat_id: str = "",
        sender_id: str = "",
        tool_names: list[str] | None = None,
        task_category: str = "",
        model: str | None = None,
        max_iterations: int = DEFAULT_MAX_ITERATIONS,
        deadline_minutes: float | None = None,
    ) -> str:
        """
        同步执行子 Agent（不创建新 asyncio.Task）。
        供 research_agent 和 delayed_task 委托调用，调用方自行处理后台 Task 和回调。
        返回研究报告文本。
        """
        _register_tools()

        selected_tools = await self._resolve_tools(tool_names, task_category, topic)
        selected_model = model or self._select_model(topic, task_category)
        display_label = label or (topic[:25] + "..." if len(topic) > 25 else topic)
        task_id = str(uuid.uuid4())[:8]

        # 有时间预算时，动态调高 max_iterations（每轮约 15-30 秒，留足余量）
        effective_iterations = max_iterations
        if deadline_minutes and deadline_minutes >= 5:
            estimated = int(deadline_minutes * 60 / 15)
            effective_iterations = max(max_iterations, estimated)

        task = SubAgentTask(
            task_id=task_id,
            topic=topic,
            label=display_label,
            tool_names=selected_tools,
            model=selected_model,
            max_iterations=effective_iterations,
            deadline=(
                time.monotonic() + deadline_minutes * 60
                if deadline_minutes else None
            ),
            chat_id=chat_id,
            sender_id=sender_id,
            task_category=task_category,
        )

        # explore 类型 + 时间预算充足 → 多模型并发探索
        use_multi = (
            task_category in ("explore", "curiosity_explore")
            and deadline_minutes
            and deadline_minutes >= MULTI_MODEL_MIN_MINUTES
        )

        logger.info(
            f"SubAgent 引擎同步执行 [{task_id}]: {display_label} | "
            f"模型={selected_model} | 工具={selected_tools} | "
            f"多模型={'是' if use_multi else '否'}"
        )

        # 注册到 task_records（以便并发计数），结束后清理
        self._task_records[task_id] = task
        try:
            if use_multi:
                return await self._multi_model_explore(task)
            return await self._agent_loop(task)
        finally:
            self._task_records.pop(task_id, None)

    # ──────────────────────────────────────────────
    # 研究成果内化
    # ──────────────────────────────────────────────

    # 内化 LLM prompt：从研究报告中提取策略洞察和关键事实
    _INTERNALIZE_SYSTEM = """从以下研究报告中提取可复用的知识。

提取两类信息：
1. strategies: 高层策略洞察（可写入运营策略库的规律性认知）
   - 如"疗愈类笔记标题用疑问句互动率更高"、"周三晚8点发布获赞概率最大"
2. facts: 具体数据/事实（值得长期记住的信息点）
   - 如"竞品@疗愈日记 粉丝12万，平均点赞800"、"山野疗愈话题浏览量2.3亿"

如果报告质量差或没有可提取的内容，返回空数组。
严格输出 JSON：{"strategies": ["策略1"], "facts": ["事实1"]}"""

    async def _internalize_result(
        self, report: str, topic: str, sender_id: str,
    ) -> None:
        """
        研究成果内化：用 aux_model 从研究报告中提取策略洞察和关键事实。
        策略 → strategies.md，事实 → Mem0。失败不影响推送流程。
        """
        # 报告过短无需内化
        if len(report) < 100:
            return

        try:
            from src.config import get_async_llm_client, llm_config
            from src.utils.rate_limit import retry_with_backoff

            # 截取报告前 3000 字（节省 token，核心信息通常在前半段）
            report_excerpt = report[:3000]

            client = get_async_llm_client(llm_config.aux_model)
            resp = await retry_with_backoff(
                client.chat.completions.create,
                model=llm_config.aux_model,
                messages=[
                    {"role": "system", "content": self._INTERNALIZE_SYSTEM},
                    {"role": "user", "content": f"研究主题：{topic}\n\n{report_excerpt}"},
                ],
                max_tokens=400,
                temperature=0.3,
                max_retries=2,
                base_delay=2.0,
            )
            text = (resp.choices[0].message.content or "").strip()

            # 鲁棒 JSON 解析
            from src.utils.json_repair import extract_json_from_llm
            data = extract_json_from_llm(text)

            if not data:
                return

            # 策略洞察 → strategies.md
            strategies = data.get("strategies", [])
            if strategies:
                from src.memory.procedural import append_realtime_strategy
                for s in strategies:
                    s = s.strip() if isinstance(s, str) else ""
                    if len(s) > 5:
                        append_realtime_strategy(f"[研究内化] {s}", public=True)

            # 关键事实 → Mem0
            facts = data.get("facts", [])
            if facts:
                from src.memory.semantic import semantic_memory
                for f in facts:
                    f = f.strip() if isinstance(f, str) else ""
                    if len(f) > 5:
                        await semantic_memory.remember(
                            f, user_id=sender_id or None,
                        )

            total = len(strategies) + len(facts)
            if total:
                logger.info(
                    f"研究内化: {len(strategies)} 条策略 + {len(facts)} 条事实 "
                    f"(topic={topic[:30]})"
                )

        except Exception as e:
            # 内化失败不阻断推送
            logger.debug(f"研究内化失败（不影响推送）: {e}")

    # ──────────────────────────────────────────────
    # 多模型并发探索（Plan → Dispatch → Aggregate）
    # ──────────────────────────────────────────────

    # Plan 阶段 system prompt：让 LLM 把主题拆成子方向
    _PLAN_PROMPT = """你是任务规划助手。给定一个研究主题和可用时间，将其拆分为 2-4 个独立的子方向。

要求：
1. 每个子方向要足够独立，可以并行研究
2. 子方向数量根据时间决定：≤5 分钟拆 2 个，5-15 分钟拆 2-3 个，>15 分钟拆 3-4 个
3. 为每个子方向写一个明确的研究指令（1-2 句话描述要搜什么、关注什么）

严格返回 JSON 数组格式（不要返回其他文字）：
[
  {"direction": "子方向名称", "instruction": "具体研究指令"},
  {"direction": "子方向名称", "instruction": "具体研究指令"}
]"""

    async def _plan_subtasks(
        self, topic: str, available_minutes: float, model_pool: list[str],
    ) -> list[dict]:
        """
        Plan 阶段：用 aux_model 将主题拆成子方向，并分配模型。
        返回 [{"direction": str, "instruction": str, "model": str}, ...]
        失败时返回空列表（调用方降级到单模型路径）。
        """
        from src.config import get_async_llm_client, llm_config
        from src.utils.rate_limit import llm_call_with_semaphore

        try:
            client = get_async_llm_client(llm_config.aux_model)
            # 加超时保护，防止 Plan 阶段耗时过长
            resp = await asyncio.wait_for(
                llm_call_with_semaphore(
                    client.chat.completions.create,
                    model=llm_config.aux_model,
                    messages=[
                        {"role": "system", "content": self._PLAN_PROMPT},
                        {
                            "role": "user",
                            "content": (
                                f"研究主题：{topic}\n"
                                f"可用时间：约 {available_minutes:.0f} 分钟"
                            ),
                        },
                    ],
                    max_tokens=500,
                    temperature=0.5,
                    max_retries=2,
                    base_delay=2.0,
                ),
                timeout=PLAN_MAX_SECONDS,
            )
            text = (resp.choices[0].message.content or "").strip()

            from src.utils.json_repair import extract_json_from_llm
            subtasks = extract_json_from_llm(text)

            if not isinstance(subtasks, list) or len(subtasks) < 2:
                logger.warning(f"Plan 阶段返回不合法，降级单模型: {text[:200]}")
                return []

            # 截断到上限，防止 LLM 返回过多子方向
            if len(subtasks) > MAX_SUBTASK_COUNT:
                logger.info(f"Plan 返回 {len(subtasks)} 个子方向，截断到 {MAX_SUBTASK_COUNT}")
                subtasks = subtasks[:MAX_SUBTASK_COUNT]

            # 轮流分配模型（Round-Robin）
            for i, st in enumerate(subtasks):
                st["model"] = model_pool[i % len(model_pool)]

            logger.info(
                f"Plan 阶段完成: {len(subtasks)} 个子方向 → "
                + ", ".join(
                    f"{st.get('direction', '?')}({st['model'].split('/')[-1]})"
                    for st in subtasks
                )
            )
            return subtasks

        except Exception as e:
            logger.warning(f"Plan 阶段失败，降级单模型: {e}")
            return []

    async def _multi_model_explore(self, task: SubAgentTask) -> str:
        """
        多模型并发探索入口。
        1. Plan: 拆子方向 + 分配模型
        2. Dispatch: asyncio.gather 并发跑各子方向
        3. Aggregate: 合并子报告为最终报告
        """
        model_pool = _get_explore_model_pool()
        if len(model_pool) < 2:
            # 模型池不足 2 个，没必要多模型，走单模型
            return await self._agent_loop(task)

        total_remaining = (task.deadline - time.monotonic()) if task.deadline else 600
        available_minutes = total_remaining / 60

        # ── Plan 阶段 ──
        plan_start = time.monotonic()
        subtasks = await self._plan_subtasks(task.topic, available_minutes, model_pool)
        plan_elapsed = time.monotonic() - plan_start

        if not subtasks:
            # Plan 失败，降级到单模型路径
            return await self._agent_loop(task)

        # ── 计算每个子方向的时间预算 ──
        # 子方向并行执行，每个都可以用满剩余时间（不是均分）
        time_for_subtasks = max(0, total_remaining - plan_elapsed - AGGREGATE_RESERVE_SECONDS)
        per_subtask_seconds = max(60, time_for_subtasks)

        logger.info(
            f"多模型探索: plan 耗时 {plan_elapsed:.1f}s, "
            f"{len(subtasks)} 个子方向并行, 每个 {per_subtask_seconds:.0f}s, "
            f"aggregate 预留 {AGGREGATE_RESERVE_SECONDS}s"
        )

        # ── Dispatch 阶段：并发执行各子方向 ──
        async def _run_subtask(st: dict) -> dict:
            """执行单个子方向，返回 {direction, model, report}"""
            direction = st.get("direction", "未命名方向")
            instruction = st.get("instruction", st.get("direction", ""))
            model = st.get("model", model_pool[0])

            # 为子方向创建独立的 SubAgentTask
            sub_task = SubAgentTask(
                task_id=f"{task.task_id}-{direction[:8]}",
                topic=f"{instruction}\n\n（总主题：{task.topic}）",
                label=direction,
                tool_names=task.tool_names,
                model=model,
                max_iterations=max(8, int(per_subtask_seconds / 15)),
                deadline=time.monotonic() + per_subtask_seconds,
                chat_id=task.chat_id,
                sender_id=task.sender_id,
            )

            try:
                report = await self._agent_loop(sub_task)
                return {"direction": direction, "model": model, "report": report}
            except Exception as e:
                logger.warning(f"子方向 [{direction}] 失败: {e}")
                return {"direction": direction, "model": model, "report": f"该方向研究失败: {e}"}

        # 并发执行所有子方向（return_exceptions=True 防止单个失败导致全部中断）
        raw_results = await asyncio.gather(
            *[_run_subtask(st) for st in subtasks],
            return_exceptions=True,
        )

        # 过滤异常结果
        results = []
        for i, r in enumerate(raw_results):
            if isinstance(r, Exception):
                direction = subtasks[i].get("direction", "?")
                logger.warning(f"子方向 [{direction}] gather 异常: {r}")
                results.append({
                    "direction": direction,
                    "model": subtasks[i].get("model", "?"),
                    "report": f"该方向研究异常: {r}",
                })
            else:
                results.append(r)

        # ── Aggregate 阶段：合并子报告 ──
        return await self._aggregate_reports(task.topic, results)

    # Aggregate 阶段 system prompt
    _AGGREGATE_PROMPT = """你是研究报告整合专家。多个研究团队分别从不同角度调研了同一主题，现在由你将它们的发现整合成一份结构清晰的最终报告。

要求：
1. 用 Markdown 格式，层次分明
2. 去除不同子报告间的重复内容
3. 保留每个关键发现的信息来源
4. 最后给出 2-3 条综合建议
5. 简洁有力，不要废话
6. 用中文"""

    async def _aggregate_reports(
        self, topic: str, sub_results: list[dict],
    ) -> str:
        """
        Aggregate 阶段：收集所有子方向报告，用 LLM 合成最终报告。
        """
        from src.config import get_async_llm_client, llm_config
        from src.utils.rate_limit import llm_call_with_semaphore

        # 组装子报告文本
        parts = []
        for r in sub_results:
            direction = r.get("direction", "?")
            model = r.get("model", "?").split("/")[-1]  # 取模型短名
            report = r.get("report", "（无内容）")
            parts.append(f"## 子方向：{direction}（{model}）\n\n{report}")

        combined = "\n\n---\n\n".join(parts)

        # 如果只有一个子报告有实质内容，直接返回不浪费 LLM 调用
        valid_reports = [r for r in sub_results if len(r.get("report", "")) > 100]
        if len(valid_reports) <= 1:
            logger.info("Aggregate: 仅 1 个有效子报告，直接返回")
            if valid_reports:
                return valid_reports[0]["report"]
            return combined

        try:
            # 用 aux_model（非 reasoning 模型）做聚合，输出稳定不会 content 为空
            client = get_async_llm_client(llm_config.aux_model)
            resp = await llm_call_with_semaphore(
                client.chat.completions.create,
                model=llm_config.aux_model,
                messages=[
                    {"role": "system", "content": self._AGGREGATE_PROMPT},
                    {
                        "role": "user",
                        "content": (
                            f"研究主题：{topic}\n\n"
                            f"以下是各子方向的研究报告：\n\n{combined}"
                        ),
                    },
                ],
                max_tokens=3000,
                temperature=0.5,
                max_retries=2,
                base_delay=2.0,
            )
            final = (resp.choices[0].message.content or "").strip()
            if final:
                return final
        except Exception as e:
            logger.warning(f"Aggregate 阶段失败，拼接子报告: {e}")

        # 降级：直接拼接子报告
        return f"# 研究报告：{topic}\n\n{combined}"

    # ──────────────────────────────────────────────
    # Agent 循环核心
    # ──────────────────────────────────────────────

    async def _run_and_notify(self, task: SubAgentTask) -> None:
        """后台执行 + 成果内化 + 结果推送（spawn 模式使用）"""
        try:
            # explore 类型 + 时间预算充足 → 多模型并发探索
            use_multi = (
                task.task_category in ("explore", "curiosity_explore")
                and task.deadline
                and (task.deadline - time.monotonic()) >= MULTI_MODEL_MIN_MINUTES * 60
            )
            if use_multi:
                report = await self._multi_model_explore(task)
            else:
                report = await self._agent_loop(task)
            task.status = "completed"
            task.result = report

            # 研究成果自动内化：提取策略洞察和关键事实，写入 strategies.md + Mem0
            await self._internalize_result(report, task.topic, task.sender_id)

            if self._result_callback and task.chat_id:
                await self._result_callback(
                    task.chat_id,
                    f"研究报告：{task.label}",
                    report,
                    "green",
                )

            # 将研究摘要注入对话历史，让后续对话能衔接研究成果
            if task.chat_id and report:
                try:
                    from src.agent.soul_agent import inject_outreach_message
                    summary = report[:500] + ("…" if len(report) > 500 else "")
                    inject_outreach_message(
                        task.chat_id,
                        f"[我刚完成了一个后台研究：{task.label}]\n{summary}",
                    )
                except Exception as e:
                    logger.debug(f"研究摘要注入对话历史失败: {e}")

            logger.info(
                f"SubAgent [{task.task_id}] 完成，报告长度: {len(report)}"
            )

        except asyncio.CancelledError:
            task.status = "cancelled"
            logger.info(f"SubAgent [{task.task_id}] 被取消")
        except Exception as e:
            task.status = "failed"
            task.result = f"研究失败: {e}"
            logger.error(f"SubAgent [{task.task_id}] 异常: {e}")
            if self._result_callback and task.chat_id:
                try:
                    await self._result_callback(
                        task.chat_id,
                        "研究任务异常",
                        f"「{task.label}」的研究遇到了问题: {e}",
                        "red",
                    )
                except Exception:
                    pass
        finally:
            # 任务结束后清理 _task_records，防止内存泄漏
            self._task_records.pop(task.task_id, None)

    async def _agent_loop(self, task: SubAgentTask) -> str:
        """
        子 Agent 核心循环。
        每轮：检查时间预算 → LLM 调用 → 如果有 tool_calls 则执行工具 → 否则返回最终报告。
        """
        from src.config import get_async_llm_client
        from src.utils.rate_limit import llm_call_with_semaphore

        client = get_async_llm_client(task.model)

        # 构建工具 schema 列表
        tools_schema = [
            _TOOL_SCHEMAS[name] for name in task.tool_names
            if name in _TOOL_SCHEMAS
        ]

        # 构建初始消息
        system_prompt = SUB_AGENT_SYSTEM_PROMPT
        # 有时间预算时，注入可用时间让 LLM 自主规划
        user_msg = f"请调研以下主题：{task.topic}"
        if task.deadline:
            remaining_min = max(0, (task.deadline - time.monotonic()) / 60)
            user_msg += f"\n\n可用时间：约 {remaining_min:.0f} 分钟。请据此规划研究的广度和深度。"

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_msg},
        ]

        # 上一次 LLM 调用的时间戳（用于 RPM 间隔保护）
        _last_llm_call = 0.0
        # 中途进度提示：根据总时间动态计算间隔（总时间的 1/3，最少 90s 最多 5min）
        _last_progress_hint = time.monotonic()
        if task.deadline:
            total_seconds = task.deadline - time.monotonic()
            _PROGRESS_INTERVAL = max(90, min(300, total_seconds / 3))
        else:
            _PROGRESS_INTERVAL = 300  # 无 deadline 时不频繁提示

        for iteration in range(task.max_iterations):
            # RPM 间隔保护：距上次 LLM 调用不足 AGENT_LOOP_MIN_INTERVAL 则等待
            elapsed = time.monotonic() - _last_llm_call
            if _last_llm_call > 0 and elapsed < AGENT_LOOP_MIN_INTERVAL:
                await asyncio.sleep(AGENT_LOOP_MIN_INTERVAL - elapsed)
            # 时间预算检查：剩余不足 → 强制出报告
            force_final = False
            if task.deadline:
                remaining = task.deadline - time.monotonic()
                if remaining < REPORT_RESERVE_SECONDS:
                    messages.append({
                        "role": "user",
                        "content": (
                            "时间即将到期，请立即整理已收集的所有信息，"
                            "给出最终研究报告。不要再调用工具。"
                        ),
                    })
                    force_final = True
                # 中途进度提示：定期告知剩余时间，引导切换方向
                elif time.monotonic() - _last_progress_hint >= _PROGRESS_INTERVAL:
                    remaining_min = remaining / 60
                    messages.append({
                        "role": "user",
                        "content": (
                            f"[进度提示] 还剩约 {remaining_min:.0f} 分钟。"
                            f"如果当前方向已经搜集够了，请切换到下一个子方向继续探索。"
                        ),
                    })
                    _last_progress_hint = time.monotonic()

            # LLM 调用（带并发控制 + 重试）
            try:
                response = await llm_call_with_semaphore(
                    client.chat.completions.create,
                    model=task.model,
                    messages=messages,
                    # 强制出报告时不传 tools，防止 LLM 继续调工具
                    tools=tools_schema if (tools_schema and not force_final) else None,
                    temperature=0.7,
                    max_tokens=2000,
                )
            except Exception as e:
                logger.error(f"SubAgent [{task.task_id}] LLM 调用失败: {e}")
                return f"研究过程中 LLM 调用失败: {e}"

            _last_llm_call = time.monotonic()
            choice = response.choices[0]
            message = choice.message

            # 有工具调用 → 执行工具，继续循环
            if message.tool_calls and not force_final:
                messages.append(message.model_dump())

                for tool_call in message.tool_calls:
                    tool_name = tool_call.function.name
                    try:
                        args = json.loads(tool_call.function.arguments)
                    except json.JSONDecodeError:
                        args = {}

                    logger.debug(
                        f"SubAgent [{task.task_id}] 迭代 {iteration + 1}: "
                        f"{tool_name}({args})"
                    )

                    result = await self._execute_tool(
                        tool_name, args, sender_id=task.sender_id,
                    )
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": result[:TOOL_RESULT_MAX_CHARS],
                    })
            else:
                # 无工具调用 = LLM 尝试输出最终报告
                report = (message.content or "").strip()

                # 时间还充裕时，不接受过早的最终报告——催促继续探索
                if report and task.deadline and not force_final:
                    remaining = task.deadline - time.monotonic()
                    # 剩余超过 3 分钟，拒绝接受，暂存为阶段性成果继续探索
                    if remaining > 180:
                        messages.append(message.model_dump())
                        messages.append({
                            "role": "user",
                            "content": (
                                f"[系统] 还剩约 {remaining / 60:.0f} 分钟，时间充裕。"
                                f"上面的内容先作为阶段性成果保留。"
                                f"请继续探索其他方向——换一个角度或追踪之前发现的有趣线索，"
                                f"用工具搜索新的关键词。最终报告等系统提醒再写。"
                            ),
                        })
                        continue

                if report:
                    return report
                # content 为空（reasoning 模型可能只输出了思考过程）→ 催促一次
                # 如果已经是最后一轮迭代就放弃，否则追加催促消息继续循环
                if iteration < task.max_iterations - 1:
                    messages.append(message.model_dump())
                    messages.append({
                        "role": "user",
                        "content": "请直接输出你的研究报告内容，不要留空。",
                    })
                    continue
                return "研究完成，但未生成报告内容。"

        # 达到最大轮次，让 LLM 做最终总结（修复 research_agent 的缺陷）
        # RPM 间隔保护
        elapsed = time.monotonic() - _last_llm_call
        if _last_llm_call > 0 and elapsed < AGENT_LOOP_MIN_INTERVAL:
            await asyncio.sleep(AGENT_LOOP_MIN_INTERVAL - elapsed)

        messages.append({
            "role": "user",
            "content": "已达到最大调用轮次。请根据已收集的所有信息，给出最终研究报告。",
        })
        try:
            response = await llm_call_with_semaphore(
                client.chat.completions.create,
                model=task.model,
                messages=messages,
                temperature=0.5,
                max_tokens=2000,
            )
            report = (response.choices[0].message.content or "").strip()
            if report:
                return report
        except Exception as e:
            logger.warning(f"SubAgent [{task.task_id}] 最终总结失败: {e}")

        return "研究达到最大轮次，已收集的信息可能不完整。"

    # ──────────────────────────────────────────────
    # 工具执行
    # ──────────────────────────────────────────────

    async def _execute_tool(
        self, name: str, args: dict, *, sender_id: str = "",
    ) -> str:
        """统一工具执行器。捕获异常返回错误信息，让 Agent 自行决策换方向。"""
        executor = _TOOL_EXECUTORS.get(name)
        if not executor:
            return f"未知工具: {name}"

        try:
            # remember 工具需要 sender_id 参数
            if name == "remember":
                result = await executor(args, sender_id=sender_id)
            else:
                result = await executor(args)

            if result is None:
                return "（工具执行成功，无返回内容）"
            return str(result)
        except Exception as e:
            logger.warning(f"SubAgent 工具 {name} 执行异常: {e}")
            return f"工具 {name} 执行失败: {e}"

    # ──────────────────────────────────────────────
    # 工具选择
    # ──────────────────────────────────────────────

    async def _resolve_tools(
        self,
        explicit_tools: list[str] | None,
        category: str,
        topic: str,
    ) -> list[str]:
        """
        三级工具选择策略：
        1. 显式指定 → 直接使用（过滤非法名称）
        2. 任务类别 → 查映射表
        3. 兜底 → LLM 自动选择
        """
        _register_tools()

        # 策略 1：显式指定
        if explicit_tools:
            valid = [t for t in explicit_tools if t in _TOOL_SCHEMAS]
            if valid:
                return valid

        # 策略 2：类别映射
        if category and category in CATEGORY_TOOL_MAP:
            return CATEGORY_TOOL_MAP[category]

        # 策略 3：LLM 自动选择
        return await self._auto_select_tools(topic)

    async def _auto_select_tools(self, topic: str) -> list[str]:
        """LLM 根据主题自动选择工具组合（aux_model，一次调用）"""
        from src.config import get_async_llm_client, llm_config
        from src.utils.rate_limit import llm_call_with_semaphore

        available_desc = "\n".join(
            f"- {name}: {schema['function']['description']}"
            for name, schema in _TOOL_SCHEMAS.items()
        )

        prompt = (
            f"根据以下研究主题，从可用工具中选择最合适的工具组合。\n"
            f"研究主题：{topic}\n\n"
            f"可用工具：\n{available_desc}\n\n"
            f'请返回 JSON 数组，如 ["web_search", "web_fetch", "xhs_search"]。\n'
            f"只选择真正需要的工具（2-5个），不要全选。不要返回其他文字。"
        )

        try:
            client = get_async_llm_client(llm_config.json_model)
            response = await llm_call_with_semaphore(
                client.chat.completions.create,
                model=llm_config.json_model,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=100,
                temperature=0.3,
            )
            text = (response.choices[0].message.content or "").strip()

            # 解析 JSON 数组
            try:
                selected = json.loads(text)
            except json.JSONDecodeError:
                match = re.search(r"\[.*\]", text)
                if match:
                    selected = json.loads(match.group())
                else:
                    selected = None

            if isinstance(selected, list):
                valid = [name for name in selected if name in _TOOL_SCHEMAS]
                if valid:
                    logger.debug(f"LLM 自动选工具: {valid}")
                    return valid
        except Exception as e:
            logger.warning(f"LLM 自动选工具失败: {e}")

        # 降级：默认搜索工具集
        return ["web_search", "web_fetch"]

    # ──────────────────────────────────────────────
    # 模型选择
    # ──────────────────────────────────────────────

    def _select_model(self, topic: str, task_category: str) -> str:
        """
        按任务复杂度自动选择模型（关键词匹配，不额外调 LLM）。
        优先级：显式 task_category > 关键词推断 > 默认
        - explore 模式（延迟任务明确指定）→ explore_model (kimi-k2.5)，独立 RPM 池
        - 高复杂度词 → chat_model (claude-opus)
        - 默认 → mem0_model (qwen3-max)
        """
        from src.config import llm_config

        # explore 模式优先 → kimi-k2.5（Agent 工具调用强、独立 RPM 池、价格低）
        if task_category in ("explore", "curiosity_explore"):
            return llm_config.explore_model

        topic_lower = topic.lower()

        # 高复杂度 → claude-opus
        if any(kw in topic_lower for kw in COMPLEX_KEYWORDS):
            return llm_config.chat_model

        # 默认 → qwen3-max（中文好、性价比高）
        return llm_config.mem0_model


# 全局单例
sub_agent_engine = SubAgentEngine()
