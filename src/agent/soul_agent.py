"""
核心运营 Agent
基于 Pydantic AI 框架，使用 Pipeline 注入的动态 system_prompt。
工具集：
  - remember：语义记忆
  - analyze_image / analyze_cover / analyze_data：图片分析
  - generate_cover / edit_image：图片生成/编辑
  - login_browser / browse_web / browse_snapshot：浏览器自动化与人工辅助登录（参考 OpenClaw 架构）
  - xhs_extract：小红书作品内容提取（通过 XHS-Downloader API）
  - search_web / fetch_page / start_research：信息采集
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import os

from pydantic_ai import Agent, RunContext, Tool
from pydantic_ai.messages import (
    ModelMessage, ModelRequest, ModelResponse, ModelMessagesTypeAdapter,
    SystemPromptPart, TextPart, ToolReturnPart, UserPromptPart,
)
from src.config import llm_config, MEMORY_DIR
from src.memory.semantic import semantic_memory
from src.utils.logger import logger

_CST = timezone(timedelta(hours=8))
_TS_PREFIX_RE = re.compile(r"^\[\d{1,2}/\d{1,2} \d{2}:\d{2}\] ")

if TYPE_CHECKING:
    from src.pipeline import ChatContext


@dataclass
class SoulDeps:
    """Agent 依赖：由 Pipeline 在 run 时注入"""
    system_prompt: str = ""
    # 当前消息附带的图片（base64 data URI 或 URL）
    images: list[str] = field(default_factory=list)
    # 当前消息附带的视频（base64 data URI 或 URL）
    videos: list[str] = field(default_factory=list)
    # Agent 生成的图片（base64），回传给 Pipeline
    generated_images: list[str] = field(default_factory=list)
    # 当前会话 ID（用于子 Agent 回调推送）
    chat_id: str = ""
    # 当前用户 ID（多用户隔离：记忆按用户写入）
    sender_id: str = ""
    # 当前会话类型（"p2p" 私聊 或 "group" 群聊，影响记忆写入目标）
    chat_type: str = "p2p"


def _dynamic_system_prompt(ctx: RunContext[SoulDeps]) -> str:
    """从 deps 读取 Pipeline 组装好的 system_prompt"""
    return ctx.deps.system_prompt or "你叫Bot，是一只法斗犬，用户的搭子和伙伴。"


async def _remember_tool(ctx: RunContext[SoulDeps], content: str) -> str:
    """
    当你发现重要信息时（用户偏好、目标、关键数据），调用此工具记住它。

    Args:
        content: 要记住的内容，建议用一句陈述句概括。
    """
    # 群聊记忆存到群空间，私聊记忆存到个人空间
    if ctx.deps.chat_type == "group":
        uid = f"group_{ctx.deps.chat_id}"
    else:
        uid = ctx.deps.sender_id or None
    await semantic_memory.remember(content, user_id=uid)
    return f"已记住: {content}"


async def _update_profile_tool(
    ctx: RunContext[SoulDeps], section: str, content: str,
) -> str:
    """
    更新用户画像（MEMORY.md）。当用户的重要身份信息发生变化时，自主调用此工具。

    使用时机（不需要用户要求，你自主判断）：
    - 用户业务方向变化（如"我不做XX了"、"我要转做YY"）
    - 用户身份信息更新（新职业、新项目、新目标）
    - 用户偏好变化（称呼、沟通风格）
    - 发现画像中有过时或不准确的信息

    注意：content 是完整替换整个板块，不是追加。保守更新，只在确认用户意图明确时才调用。

    Args:
        section: 板块名称，仅支持 "用户画像"
        content: 新的完整画像内容（替换整个 section）
    """
    allowed_sections = {"用户画像"}
    if section not in allowed_sections:
        return f"不允许更新「{section}」，仅支持: {', '.join(allowed_sections)}"
    if not content or not content.strip():
        return "content 不能为空，请提供完整的画像内容"
    # 群聊不更新个人画像
    if ctx.deps.chat_type == "group":
        return "群聊场景不支持更新个人画像"
    uid = ctx.deps.sender_id or None
    from src.memory.emotional import update_profile
    update_profile(section, content.strip(), user_id=uid)
    logger.info(f"用户画像已更新 (user={uid}): {content[:60]}")
    return f"已更新「{section}」"


async def _analyze_image_tool(ctx: RunContext[SoulDeps], question: str = "请详细分析这张图片") -> str:
    """
    分析用户发送的图片。当用户发来图片需要分析时调用此工具。
    可以分析封面图设计、数据截图、笔记截图等。

    Args:
        question: 针对图片的具体问题，如"分析这张封面图的设计"、"读取截图中的数据"
    """
    images = ctx.deps.images
    if not images:
        return "当前消息没有附带图片，请让用户发一张图片过来。"

    from src.capabilities.vision import analyze_image
    # 分析第一张图片
    result = await analyze_image(images[0], question)
    return result


async def _analyze_cover_tool(ctx: RunContext[SoulDeps]) -> str:
    """
    专业分析小红书封面图。当用户发来封面图想要优化建议时调用此工具。
    会从视觉吸引力、构图、色彩、文字等多个维度给出专业评分和建议。
    """
    images = ctx.deps.images
    if not images:
        return "当前消息没有附带图片，请让用户发一张封面图过来。"

    from src.capabilities.vision import analyze_xhs_cover
    result = await analyze_xhs_cover(images[0])
    return result


async def _analyze_data_tool(ctx: RunContext[SoulDeps]) -> str:
    """
    识别小红书数据截图。当用户发来创作者后台数据、笔记数据截图时调用此工具。
    会识别关键指标数值并给出数据分析和运营建议。
    """
    images = ctx.deps.images
    if not images:
        return "当前消息没有附带图片，请让用户发一张数据截图过来。"

    from src.capabilities.vision import analyze_xhs_data
    result = await analyze_xhs_data(images[0])
    return result


async def _analyze_video_tool(ctx: RunContext[SoulDeps], question: str = "请详细分析这个视频的内容") -> str:
    """
    分析用户发送的视频。当用户发来视频需要分析时调用此工具。
    可以分析短视频内容、竞品笔记视频、运营素材等。

    Args:
        question: 针对视频的具体问题，如"分析这个视频的内容和亮点"、"总结视频中的关键信息"
    """
    videos = ctx.deps.videos
    if not videos:
        return "当前消息没有附带视频，请让用户发一个视频过来。"

    from src.capabilities.vision import analyze_video
    result = await analyze_video(videos[0], question)
    return result


async def _generate_cover_tool(
    ctx: RunContext[SoulDeps],
    description: str,
    style: str = "清新简约",
) -> str:
    """
    生成小红书封面参考图。当用户需要封面灵感或想要看设计参考时调用此工具。

    Args:
        description: 封面内容描述，如"美妆教程分享，粉色系，干净背景"
        style: 风格，如"清新简约"、"日系文艺"、"高级质感"、"可爱卡通"
    """
    from src.capabilities.image_gen import generate_xhs_cover
    result = await generate_xhs_cover(description, style)

    if result["success"]:
        # 将生成的图片存入 deps，后续由 Pipeline 发送
        if result["image_base64"]:
            ctx.deps.generated_images.append(result["image_base64"])
        return f"封面参考图已生成！保存在: {result['image_path']}"
    else:
        return f"封面生成失败: {result['error']}"


async def _edit_image_tool(
    ctx: RunContext[SoulDeps],
    prompt: str,
    aspect_ratio: str = "3:4",
) -> str:
    """
    以图生图：基于用户发送的图片进行风格转换或编辑。
    当用户发了一张图片并要求修改风格、优化设计、生成变体时调用此工具。

    Args:
        prompt: 编辑描述，如"改成日系文艺风格"、"把背景换成粉色"、"优化排版，增加高级感"
        aspect_ratio: 宽高比，默认 3:4（小红书封面）
    """
    images = ctx.deps.images
    if not images:
        return "当前消息没有附带图片，请让用户先发一张原图过来。"

    from src.capabilities.image_gen import edit_image
    result = await edit_image(images[0], prompt, aspect_ratio)

    if result["success"]:
        if result["image_base64"]:
            ctx.deps.generated_images.append(result["image_base64"])
        return f"图片编辑完成！保存在: {result['image_path']}"
    else:
        return f"图片编辑失败: {result['error']}"


# ──────────────────────────────────────────────
# 浏览器自动化工具（参考 OpenClaw 架构）
# ──────────────────────────────────────────────

# 支持人工辅助登录的站点 → 登录/首页 URL（打开后可能跳转登录页或展示二维码）
_LOGIN_SITE_URLS = {"xiaohongshu": "https://www.xiaohongshu.com"}


async def _login_browser_tool(ctx: RunContext[SoulDeps], site: str) -> str:
    """
    请求人工辅助登录网站。Bot 会截图登录页的二维码发给用户，
    用户用手机扫码完成登录，Bot 自动保存会话。
    仅在浏览器需要登录某个网站时调用；后续 browse_web / browse_snapshot 会复用该会话。

    Args:
        site: 站点名称，如 "xiaohongshu"
    """
    from src.capabilities.browser import request_login

    login_url = _LOGIN_SITE_URLS.get(site)
    if not login_url:
        return f"暂不支持站点「{site}」，当前支持: {list(_LOGIN_SITE_URLS.keys())}"
    result = await request_login(site=site, chat_id=ctx.deps.chat_id, login_url=login_url)
    return result.get("message", "登录流程已结束")


async def _browse_web_tool(ctx: RunContext[SoulDeps], task: str, url: str = "", site: str = "") -> str:
    """
    用浏览器模拟真人操作完成复杂任务。
    适用于需要点击、输入、多步骤交互的场景。
    若目标站点需要登录，请先调用 login_browser_tool 完成扫码登录，再在本工具中传入相同 site 以复用登录态。
    注意：此工具较慢（30-60秒）且消耗较多资源，简单网页抓取请用 fetch_page。

    Args:
        task: 任务描述，如"搜索XX并提取前5条结果的标题和链接"
        url: 起始 URL（可选，不填则由 Agent 自行决定从哪里开始）
        site: 站点名（可选），与 login_browser_tool 一致时复用已保存的登录会话，如 "xiaohongshu"
    """
    from src.capabilities.browser import browse_and_act
    result = await browse_and_act(task, url or None, site=site or None)
    if result.get("screenshot_base64"):
        ctx.deps.generated_images.append(result["screenshot_base64"])
    return result.get("result", "浏览任务完成")


async def _browse_snapshot_tool(ctx: RunContext[SoulDeps], url: str, site: str = "") -> str:
    """
    用浏览器打开网页并获取完整内容快照。
    适用于 JS 动态渲染的页面（fetch_page 拿不到内容时使用此工具）。
    若需登录态，请先 login_browser_tool，再传入相同 site 复用会话。

    Args:
        url: 目标网页 URL
        site: 站点名（可选），与 login_browser_tool 一致时复用登录会话，如 "xiaohongshu"
    """
    from src.capabilities.browser import take_snapshot
    result = await take_snapshot(url, site=site or None)
    if result.get("screenshot_base64"):
        ctx.deps.generated_images.append(result["screenshot_base64"])
    return result.get("text", "页面内容获取失败")


# ──────────────────────────────────────────────
# 小红书内容提取工具（XHS-Downloader API）
# ──────────────────────────────────────────────

async def _xhs_search_tool(ctx: RunContext[SoulDeps], keyword: str) -> str:
    """
    搜索小红书站内内容。输入关键词，返回搜索结果页的笔记列表。
    需要已登录小红书（未登录时会提示先调用 login_browser）。
    适合研究竞品、分析热门内容、寻找爆款笔记灵感。

    Args:
        keyword: 搜索关键词，如"山野疗愈"、"艺术工作坊"、"周末去哪玩"
    """
    from src.capabilities.xhs import xhs_search
    result = await xhs_search(keyword)
    if result.get("screenshot_base64"):
        ctx.deps.generated_images.append(result["screenshot_base64"])
    return result["text"]


async def _xhs_extract_tool(ctx: RunContext[SoulDeps], url: str, download: bool = False) -> str:
    """
    提取小红书作品详情（标题、正文、互动数据、下载地址等）。
    只需提供作品链接即可，支持 explore 链接、discovery 链接和 xhslink 短链。
    自动使用已保存的小红书登录 cookie（若有），提高成功率。

    Args:
        url: 小红书作品链接，如 "https://www.xiaohongshu.com/explore/xxx" 或短链
        download: 是否同时将文件下载到服务器（默认 False，仅提取信息）
    """
    from src.capabilities.xhs import xhs_extract
    result = await xhs_extract(url, download)
    if result["success"]:
        return result["formatted"]
    # 检查是否因为未登录导致失败，给 Agent 明确的下一步指引
    from src.config import browser_config
    has_session = (browser_config.session_dir / "xiaohongshu.json").exists()
    if not has_session:
        return f"提取失败（未登录小红书）: {result['message']}。请先调用 login_browser 工具完成扫码登录，然后重新提取。"
    return f"提取失败: {result['message']}"


# ──────────────────────────────────────────────
# 技能系统工具
# ──────────────────────────────────────────────

async def _activate_skill_tool(ctx: RunContext[SoulDeps], skill_name: str) -> str:
    """
    激活一个技能，加载其完整执行指引到当前对话。
    查看 system_prompt 中的「可用技能」列表，当用户需求匹配某个技能时调用此工具。

    Args:
        skill_name: 技能名称（如 "xhs_content_planning"、"competitor_analysis"）
    """
    from src.skills.loader import skill_registry
    content = skill_registry.load_skill_content(skill_name)
    if content is None:
        available = [s.name for s in skill_registry.list_skills(status="active")]
        return f"技能 '{skill_name}' 不存在或已归档。可用技能: {', '.join(available)}"

    # 记录使用
    skill_registry.log_usage(skill_name, user_id=ctx.deps.sender_id)
    if skill_name.startswith("owner_"):
        from src.owner_bootstrap.reinforcement import record_skill_activation

        record_skill_activation(skill_name, sender_id=ctx.deps.sender_id)
    return f"技能已激活。以下是完整执行指引：\n\n{content}"


async def _create_skill_tool(
    ctx: RunContext[SoulDeps],
    name: str,
    label: str,
    description: str,
    triggers: list[str],
    content: str,
) -> str:
    """
    创建一个新技能。当你发现可复用的任务模式时，将其封装为技能。
    用户说"记住这个流程"、"以后也这样做"时，或你发现自己在重复相同的多步骤流程时，调用此工具。

    注意：content 必须控制在 2000 字以内，只写核心执行步骤，省略冗余说明。
    过长的 content 会导致 JSON 参数截断、工具调用失败。

    Args:
        name: 技能英文标识（小写字母+下划线），如 "weekly_topic_plan"
        label: 技能中文名称，如 "每周选题规划"
        description: 一句话描述技能用途
        triggers: 触发词列表，如 ["周选题", "每周规划"]
        content: 技能的完整执行指引（Markdown 格式，2000 字以内，只写核心步骤和关键规则）
    """
    from src.skills.loader import skill_registry
    return skill_registry.create_skill(
        name=name, label=label, description=description,
        triggers=triggers, content=content, author="self",
    )


# ──────────────────────────────────────────────
# 信息采集工具（阶段五）
# ──────────────────────────────────────────────

async def _search_web_tool(
    ctx: RunContext[SoulDeps],
    query: str,
    count: int = 10,
    time_filter: str = "",
    site_filter: list[str] | None = None,
) -> str:
    """
    搜索网页获取实时信息。当需要了解最新趋势、热门话题、竞品动态时调用。

    Args:
        query: 搜索关键词，如"小红书 山野疗愈 热门笔记"、"艺术疗愈工作坊 运营"
        count: 返回结果数量（1-50，默认10）
        time_filter: 时间过滤，可选 week/month/semiyear/year
        site_filter: 站点过滤，如 ["xiaohongshu.com"] 只搜小红书
    """
    from src.capabilities.web_search import web_search
    return await web_search(query, count, time_filter, site_filter)


async def _fetch_page_tool(ctx: RunContext[SoulDeps], url: str) -> str:
    """
    抓取网页内容。当搜索结果中某个链接有价值，需要获取详细内容时调用。

    Args:
        url: 目标网页 URL
    """
    from src.capabilities.web_fetch import web_fetch
    return await web_fetch(url)


async def _log_publish_tool(
    ctx: RunContext[SoulDeps],
    title: str,
    tags: list[str] | None = None,
) -> str:
    """
    记录一条小红书笔记发布事件。当你协助用户完成了一篇笔记的发布时调用此工具。

    Args:
        title: 笔记标题
        tags: 内容标签列表，如 ["山野疗愈", "艺术工作坊"]
    """
    from src.memory.timeline import log_publish
    log_publish(title, tags)
    return f"已记录发布：{title}"


async def _start_research_tool(ctx: RunContext[SoulDeps], topic: str, label: str = "") -> str:
    """
    启动后台研究任务，不阻塞当前对话。完成后主动推送研究报告。

    **主动调用时机**（不必等用户明确说"帮我研究"）：
    1. 用户提到一个你不了解的赛道/趋势，主动帮他调研
    2. 用户在做内容策划，你发现需要竞品数据支撑建议
    3. 用户问了一个你无法凭现有知识准确回答的行业问题
    4. 讨论到某个话题，你判断深度调研能提供更有价值的建议

    调用后你可以先给用户一个初步回答，研究报告会在后台完成后自动推送。

    Args:
        topic: 研究主题，描述越具体越好（包含赛道、角度、目的）
        label: 任务简短标签（可选，显示用）
    """
    from src.agent.research_agent import research_manager
    return await research_manager.spawn(
        topic=topic,
        label=label,
        chat_id=ctx.deps.chat_id,
    )


async def _delayed_task_tool(
    ctx: RunContext[SoulDeps],
    mode: str,
    description: str,
    duration_minutes: int,
) -> str:
    """
    创建延迟任务。两种模式：
    1. "explore" - 后台自主探索：在指定时间内持续搜索研究指定主题，到期后推送完整报告。
       适合："帮我花10分钟研究爆款趋势"、"给你10分钟自由探索"
    2. "reminder" - 定时提醒：在指定时间后回来提醒用户。
       适合："30分钟后提醒我发帖"、"10分钟后回来看看"

    Args:
        mode: 任务模式，"explore"（后台探索）或 "reminder"（定时提醒）
        description: 探索方向（explore模式）或提醒内容（reminder模式），描述越具体越好
        duration_minutes: 延迟时长（分钟），范围 1-120
    """
    from src.scheduler.delayed_task import delayed_task_manager, TaskMode

    # 模式校验
    try:
        task_mode = TaskMode(mode)
    except ValueError:
        return f"无效的模式「{mode}」，请使用 explore（后台探索）或 reminder（定时提醒）"

    return await delayed_task_manager.create_task(
        mode=task_mode,
        description=description,
        duration_minutes=duration_minutes,
        chat_id=ctx.deps.chat_id,
        sender_id=ctx.deps.sender_id,
    )


async def _list_tasks_tool(ctx: RunContext[SoulDeps]) -> str:
    """
    列出当前用户所有运行中的延迟任务（包括后台探索和定时提醒）。
    用于查看任务状态、获取任务 ID（便于取消）。
    """
    from src.scheduler.delayed_task import delayed_task_manager

    records = [
        t for t in delayed_task_manager._task_records.values()
        if t.sender_id == ctx.deps.sender_id and t.status == "running"
    ]
    if not records:
        return "当前没有运行中的延迟任务。"

    lines = []
    for t in records:
        mode_label = "后台探索" if t.mode.value == "explore" else "定时提醒"
        lines.append(f"- [{t.task_id}] {mode_label}: {t.description[:30]} ({t.duration_minutes}分钟)")
    return f"运行中的任务（{len(records)} 个）：\n" + "\n".join(lines)


async def _cancel_task_tool(ctx: RunContext[SoulDeps], task_id: str) -> str:
    """
    取消一个运行中的延迟任务（后台探索或定时提醒）。

    Args:
        task_id: 要取消的任务 ID，可通过 list_tasks 获取
    """
    from src.scheduler.delayed_task import delayed_task_manager
    return await delayed_task_manager.cancel_task(task_id, ctx.deps.sender_id)
# 设计目标：像人一样连贯对话，不因时间或重启而遗忘
# ──────────────────────────────────────────────

# 最多保留的真实用户轮数（按 user-prompt 出现次数计，非原始消息条数）
_MAX_HISTORY_TURNS = 30
# 工具返回内容截断上限（防止搜索/浏览等大工具结果膨胀历史）
_TOOL_RESULT_MAX_LEN = 300

# 持久化目录
_HISTORY_DIR = MEMORY_DIR / "chat_history"

# 内存缓存（避免每次都读磁盘）
_chat_cache: dict[str, list[ModelMessage]] = {}


def _history_path(chat_id: str) -> Path:
    """对话历史文件路径"""
    _HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = chat_id.replace("/", "_").replace("\\", "_")
    return _HISTORY_DIR / f"{safe_name}.json"


def _get_history(chat_id: str) -> list[ModelMessage]:
    """获取对话历史：优先内存缓存，否则从磁盘恢复"""
    if chat_id in _chat_cache:
        return _chat_cache[chat_id]

    path = _history_path(chat_id)
    if path.exists():
        try:
            raw = path.read_bytes()
            messages = ModelMessagesTypeAdapter.validate_json(raw)
            _chat_cache[chat_id] = messages
            logger.debug(f"对话历史已从磁盘恢复: {chat_id} ({len(messages)} 条)")
            return messages
        except Exception as e:
            logger.warning(f"对话历史恢复失败: {chat_id}: {e}")
    return []


def _save_history(chat_id: str, messages: list[ModelMessage]) -> None:
    """
    保存对话历史：
    1. 去除旧 system prompt
    2. 截断过大的工具返回结果（安全网）
    3. 为用户消息添加时间戳前缀（防止 LLM 被旧对话时间表述带偏）
    4. 按真实用户轮次裁剪（而非原始消息条数）
    5. 写内存 + 磁盘
    """
    # ── 1. 去除 SystemPromptPart ──
    cleaned: list[ModelMessage] = []
    for msg in messages:
        if isinstance(msg, ModelRequest):
            filtered_parts = [p for p in msg.parts if not isinstance(p, SystemPromptPart)]
            if filtered_parts:
                cleaned.append(ModelRequest(parts=filtered_parts))
        else:
            cleaned.append(msg)

    # ── 2. 截断过大的工具返回内容（xhs_search/browse_web 可达数万字符） ──
    for msg in cleaned:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if (isinstance(part, ToolReturnPart)
                        and isinstance(part.content, str)
                        and len(part.content) > _TOOL_RESULT_MAX_LEN):
                    part.content = part.content[:_TOOL_RESULT_MAX_LEN] + "…(已截断)"

    # ── 3. 为用户消息添加时间戳前缀（帮助 LLM 区分新旧对话时间） ──
    for msg in cleaned:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if (isinstance(part, UserPromptPart)
                        and isinstance(part.content, str)
                        and not _TS_PREFIX_RE.match(part.content)):
                    ts = getattr(part, "timestamp", None)
                    if ts:
                        local = ts.astimezone(_CST)
                        part.content = f"[{local.month}/{local.day} {local.hour:02d}:{local.minute:02d}] {part.content}"

    # ── 4. 按真实用户轮次裁剪 ──
    # 找到每个用户轮次在 cleaned 中的起始索引
    turn_starts: list[int] = []
    for idx, msg in enumerate(cleaned):
        if isinstance(msg, ModelRequest):
            if any(isinstance(p, UserPromptPart) for p in msg.parts):
                turn_starts.append(idx)
    # 超出上限时，从最早的轮次切掉（保留完整轮次边界）
    if len(turn_starts) > _MAX_HISTORY_TURNS:
        cut_idx = turn_starts[-_MAX_HISTORY_TURNS]
        cleaned = cleaned[cut_idx:]

    # ── 5. 写入缓存 + 磁盘 ──
    _chat_cache[chat_id] = cleaned
    try:
        json_bytes = ModelMessagesTypeAdapter.dump_json(cleaned)
        path = _history_path(chat_id)
        path.write_bytes(json_bytes)
    except Exception as e:
        logger.warning(f"对话历史持久化失败: {chat_id}: {e}")


def inject_outreach_message(chat_id: str, assistant_text: str) -> None:
    """
    将自主触达/早问候消息注入对话历史。

    outreach.py 和 proactive.py 通过 _bot_ref.send_text() 直接发送消息，
    绕过了 Pipeline 和对话历史管理。导致用户回复触达消息时，bot 看到的历史
    是上一次通过 Pipeline 处理的对话，上下文完全错位。

    本函数在触达消息发送成功后调用，将 assistant 消息追加到对话历史中，
    使后续用户回复能正确衔接上下文。
    """
    if not chat_id or not assistant_text or not assistant_text.strip():
        return
    history = _get_history(chat_id)
    # 构造 ModelResponse（助手消息），追加到历史末尾
    outreach_msg = ModelResponse(parts=[TextPart(content=assistant_text.strip())])
    history.append(outreach_msg)
    _save_history(chat_id, history)
    logger.info(f"触达消息已注入对话历史: {chat_id} ({assistant_text[:40]}...)")


# 延迟初始化
_soul_agent: Agent[SoulDeps, str] | None = None


def _get_agent() -> Agent[SoulDeps, str]:
    global _soul_agent
    if _soul_agent is None:
        # 通过环境变量传入七牛云 API 的 base_url（Pydantic AI 自动读取）
        os.environ.setdefault("OPENAI_BASE_URL", llm_config.openai_base_url)
        os.environ.setdefault("OPENAI_API_KEY", llm_config.openai_api_key)
        model_name = f"openai:{llm_config.chat_model}"
        _soul_agent = Agent(
            model=model_name,
            deps_type=SoulDeps,
            instructions=_dynamic_system_prompt,
            tools=[
                # 记忆工具
                Tool(_remember_tool),
                Tool(_update_profile_tool),
                # 图片分析工具
                Tool(_analyze_image_tool),
                Tool(_analyze_cover_tool),
                Tool(_analyze_data_tool),
                Tool(_generate_cover_tool),
                Tool(_edit_image_tool),
                # 视频分析工具
                Tool(_analyze_video_tool),
                # 浏览器自动化工具
                Tool(_login_browser_tool),
                Tool(_browse_web_tool),
                Tool(_browse_snapshot_tool),
                # 小红书站内搜索 + 内容提取
                Tool(_xhs_search_tool),
                Tool(_xhs_extract_tool),
                # 信息采集工具
                Tool(_search_web_tool),
                Tool(_fetch_page_tool),
                Tool(_start_research_tool),
                # 延迟任务工具（后台探索 + 定时提醒 + 任务管理）
                Tool(_delayed_task_tool),
                Tool(_list_tasks_tool),
                Tool(_cancel_task_tool),
                # 发布记录工具
                Tool(_log_publish_tool),
                # 技能系统工具
                Tool(_activate_skill_tool),
                Tool(_create_skill_tool),
            ],
        )
        logger.info(f"Soul Agent 初始化完成，模型: {llm_config.chat_model} @ {llm_config.openai_base_url}")
    return _soul_agent


async def _try_fallback_chain(agent, user_msg, deps, history, reason: str):
    """
    沿 chat_fallback_chain 链式降级尝试对话。

    降级链：gpt-5-pro → gpt-5-chat → glm-5。
    每个模型走独立 RPM 池，互不干扰。全部失败则抛出最后一个异常。
    """
    chain = llm_config.chat_fallback_chain
    if not chain:
        raise RuntimeError(f"{reason}，且无可用降级模型")

    last_err = None
    for i, model in enumerate(chain):
        try:
            fallback = f"openai:{model}"
            logger.warning(f"{reason}，降级到 {model}")
            result = await agent.run(
                user_msg, deps=deps, message_history=history or None, model=fallback,
            )
            if i > 0:
                logger.info(f"对话降级第{i+1}层成功: {model}")
            return result
        except Exception as e:
            last_err = e
            logger.warning(f"对话降级 {model} 也失败: {type(e).__name__}: {str(e)[:80]}")
            continue

    logger.error(f"对话降级链 {len(chain)} 个模型全部失败")
    raise last_err  # type: ignore[misc]


async def run_with_context(ctx: ChatContext) -> None:
    """
    Pipeline 的 agent_runner：使用 ctx.system_prompt 和 ctx.user_message 调用 Agent。
    支持图片消息：将 ctx.images 传入 Agent deps，Agent 可通过工具分析图片。
    先执行内心独白，再将内心想法注入 system_prompt。
    """
    # 1. 生成内心独白（pre-agent cognitive step）
    from src.mind.inner_voice import generate_inner_voice
    await generate_inner_voice(ctx)

    # 2. 刷新时间块：确保 system_prompt 中的时间是 agent 调用前的实时时间
    from src.mind.time_awareness import refresh_time_in_prompt
    refresh_time_in_prompt(ctx)

    # 3. 将内心独白追加到 system_prompt（不展示给用户，仅影响回复）
    if getattr(ctx, "inner_thoughts", None):
        ctx.system_prompt = (ctx.system_prompt or "") + "\n\n---\n\n## 你此刻的内心想法（不要直接说出来，但让它影响你的回复）\n" + ctx.inner_thoughts

    agent = _get_agent()
    deps = SoulDeps(
        system_prompt=ctx.system_prompt or "你叫Bot，是一只法斗犬，用户的搭子和伙伴。",
        images=ctx.images,
        videos=getattr(ctx, "videos", []),
        chat_id=ctx.chat_id,
        sender_id=ctx.sender_id,
        chat_type=getattr(ctx, "chat_type", "p2p"),
    )

    # 工具使用驱动：注入到 system_prompt 末尾，让模型知道何时该主动调工具
    _tool_strategy = """
## 工具使用原则（你必须遵守）

你拥有强大的工具集，**不要只靠自身知识回答**，遇到以下情况必须主动调用工具：

1. **用户提到你不确定的事实/数据** → 调 search_web 查证，不要编造
2. **用户聊到某个赛道/趋势/竞品** → 调 search_web 或 xhs_search 搜集数据再回答
3. **用户分享了重要信息（偏好、目标、变化）** → 调 remember 主动记住
4. **用户画像有过时信息** → 调 update_profile 更新
5. **话题需要深度调研（超出几句话能解决的）** → 调 start_research 后台研究
6. **不确定用户说过什么** → 宁可调 search_web 查，也不要瞎猜

**禁止行为**：面对事实性问题时只靠记忆输出模糊回答。你有工具，用它。"""

    ctx.system_prompt = (ctx.system_prompt or "") + "\n\n---\n" + _tool_strategy

    # 有图片时，追加工具提示，让 Agent 根据用户意图选择合适的图片工具
    user_msg = ctx.user_message
    if ctx.images:
        image_count = len(ctx.images)
        tool_hint = (
            f"\n\n[附带 {image_count} 张图片，可用工具："
            f"analyze_image（分析图片）、analyze_cover（封面评分）、"
            f"analyze_data（数据截图识别）、edit_image（以图生图/风格转换）。"
            f"请根据用户意图选择合适的工具。]"
        )
        if user_msg in ("请帮我分析这张图片", ""):
            user_msg = f"我发了 {image_count} 张图片，请帮我分析一下。{tool_hint}"
        else:
            user_msg = f"{user_msg}{tool_hint}"

    # 有视频时，追加工具提示
    if deps.videos:
        video_count = len(deps.videos)
        video_hint = (
            f"\n\n[附带 {video_count} 个视频，可用工具："
            f"analyze_video（分析视频内容、竞品视频、运营素材等）。"
            f"请根据用户意图分析视频。]"
        )
        if user_msg in ("请帮我分析这个视频", ""):
            user_msg = f"我发了 {video_count} 个视频，请帮我分析一下。{video_hint}"
        else:
            user_msg = f"{user_msg}{video_hint}"

    # 获取对话历史，支持多轮连贯对话
    history = _get_history(ctx.chat_id)

    # 调用 Agent，失败时沿 chat_fallback_chain 链式降级
    from pydantic_ai.exceptions import ModelHTTPError, UnexpectedModelBehavior

    # 最多重试 3 次：七牛云网关偶发返回畸形 tool_calls（arguments=null），
    # openai SDK 验证失败，错误特征是 "validation errors for ChatCompletion"
    max_attempts = 3
    for attempt in range(max_attempts):
        try:
            result = await agent.run(user_msg, deps=deps, message_history=history or None)
            break  # 成功，跳出重试
        except ModelHTTPError as e:
            if e.status_code == 429:
                # 429 限流：沿降级链依次尝试
                result = await _try_fallback_chain(
                    agent, user_msg, deps, history, "chat_model 触发 429"
                )
                break
            # 422 等非 429 HTTP 错误：工具参数过长导致 JSON 截断等
            if e.status_code in (400, 422) and attempt < max_attempts - 1:
                logger.warning(
                    f"API 返回 {e.status_code}（工具参数可能过长），"
                    f"重试第 {attempt + 2}/{max_attempts} 次"
                )
                import asyncio
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            # 其他 HTTP 错误走降级链
            result = await _try_fallback_chain(
                agent, user_msg, deps, history,
                f"chat_model HTTP {e.status_code}",
            )
            break
        except UnexpectedModelBehavior as e:
            # pydantic-ai 工具重试超限（如 LLM 生成过长参数导致 JSON 截断，重试后仍失败）
            logger.warning(f"Agent 工具调用异常: {e}，走降级链")
            result = await _try_fallback_chain(
                agent, user_msg, deps, history, f"工具调用异常: {str(e)[:60]}",
            )
            break
        except Exception as e:
            err_str = str(e)
            # 七牛云网关偶发返回畸形响应，openai SDK 解析失败
            # 特征: "validation errors for ChatCompletion"（涵盖 arguments=null、custom 字段缺失等）
            is_gateway_glitch = "validation error" in err_str and "ChatCompletion" in err_str
            if is_gateway_glitch and attempt < max_attempts - 1:
                logger.warning(
                    f"API 返回畸形响应（openai SDK 验证失败），重试第 {attempt + 2}/{max_attempts} 次"
                )
                import asyncio
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            raise
    else:
        # 所有重试都失败，沿降级链兜底
        result = await _try_fallback_chain(
            agent, user_msg, deps, history, f"主模型连续 {max_attempts} 次畸形响应"
        )

    raw_reply = result.output or ""

    # 过滤 <thinking> 标签泄露（部分模型会将思考过程原样输出）
    raw_reply = re.sub(r"<thinking>.*?</thinking>", "", raw_reply, flags=re.DOTALL).strip()
    # 兜底：过滤掉不完整的 <thinking> 开头（模型输出被截断的情况）
    if raw_reply.startswith("<thinking>"):
        raw_reply = re.sub(r"^<thinking>.*", "", raw_reply, flags=re.DOTALL).strip()

    # 空回复兜底：模型返回空内容时给一个自然的默认回复
    if not raw_reply:
        raw_reply = "嗯…我刚才走神了🐶 你再说一遍？"

    ctx.reply = raw_reply

    # 提取本轮使用的工具名称，供 after_chat 自省
    tools_used = set()
    for msg in result.new_messages():
        for part in getattr(msg, 'parts', []):
            if hasattr(part, 'tool_name') and part.tool_name:
                # 清洗名称：去掉前缀 _ 和后缀 _tool，让自省更易读
                name = part.tool_name.strip('_')
                if name.endswith('_tool'):
                    name = name[:-5]
                tools_used.add(name)
    ctx.tools_used = sorted(tools_used)

    # 保存对话历史（包含本轮对话），供下次使用
    _save_history(ctx.chat_id, result.all_messages())

    # 将 Agent 生成的图片回传给 Pipeline
    if deps.generated_images:
        ctx.reply_images.extend(deps.generated_images)

    logger.info(f"回复: {ctx.reply[:80]}..." +
                (f" + {len(ctx.reply_images)} 张图片" if ctx.reply_images else "") +
                f" (历史: {len(history)}条)")


# 兼容阶段一：无 Pipeline 时直接对话（无记忆）
async def chat(user_message: str) -> str:
    """仅文本对话，无 context 注入（供未接入 Pipeline 时使用）"""
    from src.config import load_soul_persona

    agent = _get_agent()
    deps = SoulDeps(system_prompt=load_soul_persona())
    result = await agent.run(user_message, deps=deps)
    return result.output
