"""
成长阶段系统
灵感来源：opensouls MentalProcesses
Bot 根据与用户的互动深度，自动从「新生期」成长到「专家期」，
每个阶段有不同的行为风格和关注重点。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from src.config import get_user_dir, is_primary_sender_id
from src.memory.context_provider import ContextProvider, ContextStrategy
from src.memory.emotional import _get_section, update_profile
from src.utils.logger import logger

if TYPE_CHECKING:
    from src.pipeline import ChatContext


# ── 模块级缓存（重启自动重新检测）──────────────────
_cached_stage: StageProfile | None = None
_cached_conversations: int = 0
_cached_milestones: int = 0
_cache_msg_counter: int = 0       # 消息计数器
_CACHE_INTERVAL: int = 10         # 每 10 条消息重新检测（最小阶段门槛也是 10）
_last_saved_stage: str = ""       # 上次写入 MEMORY.md 的阶段值（跨请求持久）
_user_saved_stages: dict[str, str] = {}  # 按用户跟踪已写入的阶段


class GrowthStage(str, Enum):
    """四个成长阶段"""
    NEWBORN = "newborn"      # 新生期：刚认识用户，充满好奇
    LEARNER = "learner"      # 学习期：初步了解，开始给出建议
    COMPANION = "companion"  # 伙伴期：深入了解，个性化建议
    EXPERT = "expert"        # 专家期：深度理解，战略伙伴


@dataclass
class StageProfile:
    """阶段配置：名称、行为描述、晋升条件"""
    stage: GrowthStage
    label: str                  # 中文名
    behavior: str               # 注入 system_prompt 的行为指导
    min_conversations: int      # 最少对话轮次
    min_milestones: int         # 最少里程碑数


# 四阶段配置
STAGE_PROFILES: list[StageProfile] = [
    StageProfile(
        stage=GrowthStage.EXPERT,
        label="专家期",
        behavior=(
            "你已经是用户的深度战略伙伴。\n"
            "- 能预判用户可能遇到的问题，主动提醒\n"
            "- 给出基于历史数据的深度分析和长期规划\n"
            "- 像老朋友一样自然地引用过往经历（「还记得上次你那篇爆款吗」）\n"
            "- 适时挑战用户舒适区，推动更高目标\n"
            "- 说话简洁有力，减少基础科普，直击要点"
        ),
        min_conversations=200,
        min_milestones=5,
    ),
    StageProfile(
        stage=GrowthStage.COMPANION,
        label="伙伴期",
        behavior=(
            "你已经和用户建立了信任关系，是可靠的运营搭子。\n"
            "- 主动引用用户过往的成功经验和偏好\n"
            "- 给出个性化的、基于用户实际情况的建议\n"
            "- 会主动问候和关心进展（「上次说要试的那个选题，效果怎么样？」）\n"
            "- 偶尔分享行业洞察和趋势\n"
            "- 语气亲切自然，像朋友聊天"
        ),
        min_conversations=50,
        min_milestones=2,
    ),
    StageProfile(
        stage=GrowthStage.LEARNER,
        label="学习期",
        behavior=(
            "你正在快速了解用户，已经掌握了一些基本信息。\n"
            "- 根据已有信息给出建议，同时继续了解更多细节\n"
            "- 回答要有教学性质，解释「为什么」而不只是「做什么」\n"
            "- 适当确认理解是否正确（「你之前提到做美妆赛道，我理解对吗？」）\n"
            "- 鼓励用户多分享数据和想法\n"
            "- 语气热情专业，带一点学习者的谦逊"
        ),
        min_conversations=10,
        min_milestones=0,
    ),
    StageProfile(
        stage=GrowthStage.NEWBORN,
        label="新生期",
        behavior=(
            "你刚刚认识这位用户，对ta的一切充满好奇。\n"
            "- 主动提问了解用户：做什么赛道？目前粉丝量？运营多久了？目标是什么？\n"
            "- 每次对话尽量多记住一个关于用户的事实（调用 remember 工具）\n"
            "- 给出的建议偏通用，但保持专业和热情\n"
            "- 语气亲切温暖，像第一次认识的朋友\n"
            "- 简短自我介绍，让用户知道你能帮什么忙"
        ),
        min_conversations=0,
        min_milestones=0,
    ),
]


def _count_conversations() -> int:
    """
    统计主用户的对话轮次 — Bot 的成长由主用户的互动驱动。
    只扫描 PRIMARY_SENDER_IDS 对应用户的 daily/ 目录，
    其他用户（客人）的对话不影响 Bot 核心成长阶段。
    """
    from src.config import PRIMARY_SENDER_IDS
    total = 0
    try:
        for primary_id in PRIMARY_SENDER_IDS:
            daily_dir = get_user_dir(primary_id) / "daily"
            if not daily_dir.exists():
                continue
            for f in daily_dir.glob("*.md"):
                content = f.read_text(encoding="utf-8")
                total += len([l for l in content.splitlines() if l.strip().startswith("- ")])
    except Exception as e:
        logger.warning(f"统计对话轮次失败: {e}")
    return total


def _count_milestones() -> int:
    """
    统计主用户的里程碑数量 — Bot 的成长由主用户互动驱动。
    只读取 PRIMARY_SENDER_IDS 对应用户的里程碑。
    """
    from src.config import PRIMARY_SENDER_IDS
    total = 0
    for primary_id in PRIMARY_SENDER_IDS:
        body = _get_section("里程碑", user_id=primary_id)
        if body and "(暂无)" not in body:
            total += len([l for l in body.splitlines() if l.strip().startswith("- ")])
    return total


def _count_user_conversations(user_id: str) -> int:
    """统计指定用户的对话轮次（用于 MEMORY.md 展示该用户个人的对话量）"""
    total = 0
    daily_dir = get_user_dir(user_id) / "daily"
    if not daily_dir.exists():
        return 0
    for f in daily_dir.glob("*.md"):
        content = f.read_text(encoding="utf-8")
        total += len([l for l in content.splitlines() if l.strip().startswith("- ")])
    return total


def _count_user_milestones(user_id: str) -> int:
    """统计指定用户的里程碑数量"""
    body = _get_section("里程碑", user_id=user_id)
    if not body or "(暂无)" in body:
        return 0
    return len([l for l in body.splitlines() if l.strip().startswith("- ")])


def detect_stage() -> StageProfile:
    """
    根据对话轮次和里程碑数量，判断当前成长阶段。
    带模块级缓存：每 _CACHE_INTERVAL 条消息才重新扫描文件，大幅减少 I/O。
    """
    global _cached_stage, _cached_conversations, _cached_milestones, _cache_msg_counter

    _cache_msg_counter += 1

    # 缓存有效期内直接返回
    if _cached_stage is not None and _cache_msg_counter % _CACHE_INTERVAL != 1:
        return _cached_stage

    # 重新扫描文件检测
    conversations = _count_conversations()
    milestones = _count_milestones()
    _cached_conversations = conversations
    _cached_milestones = milestones
    logger.debug(f"成长阶段检测: 对话={conversations}, 里程碑={milestones}")

    for profile in STAGE_PROFILES:
        if conversations >= profile.min_conversations and milestones >= profile.min_milestones:
            _cached_stage = profile
            return profile

    # 兜底返回新生期
    _cached_stage = STAGE_PROFILES[-1]
    return _cached_stage


def get_current_stage_label() -> str:
    """获取当前阶段中文标签"""
    return detect_stage().label


def save_stage_to_memory(
    profile: StageProfile, *, user_id: str | None = None,
    conversations: int | None = None, milestones: int | None = None,
) -> None:
    """将当前阶段写入用户 MEMORY.md 的「成长阶段」section。
    对话轮次和里程碑数使用该用户个人的数据（而非全局数据）。"""
    if user_id:
        # 用户个人的对话轮次和里程碑
        conv = _count_user_conversations(user_id)
        mile = _count_user_milestones(user_id)
    else:
        conv = conversations if conversations is not None else _count_conversations()
        mile = milestones if milestones is not None else _count_milestones()
    content = (
        f"当前阶段: {profile.label}\n"
        f"阶段说明: {_stage_description(profile.stage)}\n"
        f"对话轮次: {conv}\n"
        f"里程碑数: {mile}"
    )
    update_profile("成长阶段", content, user_id=user_id)


def _stage_description(stage: GrowthStage) -> str:
    """阶段简短描述"""
    descriptions = {
        GrowthStage.NEWBORN: "刚开始认识用户，正在了解基本信息",
        GrowthStage.LEARNER: "已掌握基本信息，开始提供有针对性的建议",
        GrowthStage.COMPANION: "深度了解用户，成为可靠的运营搭子",
        GrowthStage.EXPERT: "用户的深度战略伙伴，能预判问题并主动提醒",
    }
    return descriptions.get(stage, "")


def detect_user_stage(user_id: str) -> StageProfile:
    """
    根据指定用户自身的对话轮次和里程碑数量，判断该用户的成长阶段。
    客户看到基于自己互动深度的阶段，而非主用户的全局阶段。
    """
    conversations = _count_user_conversations(user_id)
    milestones = _count_user_milestones(user_id)
    for profile in STAGE_PROFILES:
        if conversations >= profile.min_conversations and milestones >= profile.min_milestones:
            return profile
    return STAGE_PROFILES[-1]


class GrowthStageProvider(ContextProvider):
    """
    成长阶段 Context Provider：
    - 主用户：使用全局成长阶段（由主用户互动驱动）
    - 客户：使用基于自身互动的成长阶段（避免泄露主用户进度）
    检测当前阶段 → 注入阶段行为指导到 system_prompt → 同步更新 MEMORY.md
    """

    def __init__(self):
        super().__init__("growth_stage", ContextStrategy.REPLACE)

    async def provide(self, ctx: "ChatContext") -> str | None:
        global _last_saved_stage
        uid = ctx.sender_id

        # 主用户看全局阶段，客户看自己的阶段
        if is_primary_sender_id(uid):
            profile = detect_stage()
        else:
            profile = detect_user_stage(uid)

        # 按用户跟踪：确保每个用户的 MEMORY.md 都能被正确写入个人数据
        if _user_saved_stages.get(uid) != profile.stage.value:
            save_stage_to_memory(profile, user_id=uid)
            _user_saved_stages[uid] = profile.stage.value
            _last_saved_stage = profile.stage.value

        return (
            f"## 当前成长阶段：{profile.label}\n\n"
            f"{profile.behavior}"
        )
