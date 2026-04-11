"""
目标驱动系统
管理短期/长期目标，供 GoalsProvider 注入 system_prompt，反思引擎可提取与更新目标。
短期目标超过 7 天未完成自动归档为"已放弃"。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from src.mind.state import get_goals, load_mind_state, save_mind_state, update_goals
from src.config import get_user_dir


# 目标进度可选值
PROGRESS_VALUES = ("未开始", "进行中", "已完成", "已放弃")

# 短期目标过期天数（超过则自动归档为"已放弃"）
SHORT_TERM_EXPIRY_DAYS = 7


def _expire_stale_goals(goals: dict) -> bool:
    """
    将超过 SHORT_TERM_EXPIRY_DAYS 天且未完成的短期目标标记为"已放弃"。
    返回是否有变更。
    """
    changed = False
    now = datetime.now()
    for g in goals.get("short_term", []):
        if not isinstance(g, dict):
            continue
        if g.get("progress") in ("已完成", "已放弃"):
            continue
        created = g.get("created_at", "")
        if not created:
            continue
        try:
            created_dt = datetime.fromisoformat(created)
            if (now - created_dt) > timedelta(days=SHORT_TERM_EXPIRY_DAYS):
                g["progress"] = "已放弃"
                changed = True
        except (ValueError, TypeError):
            continue
    return changed


def get_goals_for_prompt() -> str:
    """格式化为 system_prompt 用的目标描述（自动过期 + 过滤已结束的目标）"""
    state = load_mind_state()
    goals = state.get("goals", {"short_term": [], "long_term": [], "updated_at": ""})

    # 先执行过期清理
    if _expire_stale_goals(goals):
        goals["updated_at"] = datetime.now().isoformat()
        state["goals"] = goals
        save_mind_state(state)

    # 只展示进行中/未开始的目标
    active_statuses = ("未开始", "进行中")
    short_term = [g for g in (goals.get("short_term") or [])
                  if isinstance(g, dict) and g.get("progress") in active_statuses]
    long_term = [g for g in (goals.get("long_term") or [])
                 if isinstance(g, dict) and g.get("progress") in active_statuses]

    lines = []
    if short_term:
        lines.append("**短期目标（本周）**")
        for g in short_term[:5]:
            content = g.get("content", "")
            progress = g.get("progress", "进行中")
            if content:
                lines.append(f"- {content}（{progress}）")
        lines.append("")
    if long_term:
        lines.append("**长期目标**")
        for g in long_term[:3]:
            content = g.get("content", "")
            progress = g.get("progress", "未开始")
            if content:
                lines.append(f"- {content}（{progress}）")

    if not lines:
        return ""
    return "\n".join(lines).strip()


def _ensure_goal_item(g: dict) -> dict:
    """确保单条目标有 content、progress、created_at"""
    return {
        "content": g.get("content", ""),
        "progress": g.get("progress", "未开始") if g.get("progress") in PROGRESS_VALUES else "未开始",
        "created_at": g.get("created_at") or datetime.now().isoformat(),
    }


def add_goal(content: str, term: str = "short_term", progress: str = "未开始") -> None:
    """新增一条目标。term 为 short_term 或 long_term"""
    if not content or progress not in PROGRESS_VALUES:
        return
    state = load_mind_state()
    goals = state.get("goals", {"short_term": [], "long_term": [], "updated_at": ""})
    key = term if term in ("short_term", "long_term") else "short_term"
    lst = list(goals.get(key, []))
    lst.append(_ensure_goal_item({"content": content, "progress": progress}))
    goals[key] = lst
    goals["updated_at"] = datetime.now().isoformat()
    state["goals"] = goals
    save_mind_state(state)


def update_goal_progress(term: str, index: int, progress: str) -> bool:
    """更新某条目标的进度。index 从 0 开始。"""
    if progress not in PROGRESS_VALUES:
        return False
    state = load_mind_state()
    goals = state.get("goals", {"short_term": [], "long_term": [], "updated_at": ""})
    key = term if term in ("short_term", "long_term") else "short_term"
    lst = goals.get(key, [])
    if index < 0 or index >= len(lst):
        return False
    lst[index] = _ensure_goal_item({**lst[index], "progress": progress})
    goals[key] = lst
    goals["updated_at"] = datetime.now().isoformat()
    state["goals"] = goals
    save_mind_state(state)
    return True


def set_goals_from_reflection(short_term: list[dict] | None = None, long_term: list[dict] | None = None) -> None:
    """由反思引擎调用：批量设置全局目标（每条需含 content、progress、created_at）"""
    state = load_mind_state()
    goals = state.get("goals", {"short_term": [], "long_term": [], "updated_at": ""})
    if short_term is not None:
        goals["short_term"] = [_ensure_goal_item(g) for g in short_term if isinstance(g, dict) and g.get("content")]
    if long_term is not None:
        goals["long_term"] = [_ensure_goal_item(g) for g in long_term if isinstance(g, dict) and g.get("content")]
    goals["updated_at"] = datetime.now().isoformat()
    state["goals"] = goals
    save_mind_state(state)


# ── per-user 目标（用户间互不影响） ──────────────────


import json
from pathlib import Path

_DEFAULT_USER_GOALS: dict[str, Any] = {
    "short_term": [],
    "long_term": [],
    "updated_at": "",
}


def _user_goals_file(user_id: str) -> Path:
    """获取用户专属目标文件路径"""
    return get_user_dir(user_id) / "goals.json"


def load_user_goals(user_id: str) -> dict[str, Any]:
    """加载用户的目标。不存在则返回空模板"""
    path = _user_goals_file(user_id)
    if not path.exists():
        return json.loads(json.dumps(_DEFAULT_USER_GOALS))
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return json.loads(json.dumps(_DEFAULT_USER_GOALS))


def save_user_goals(user_id: str, goals: dict[str, Any]) -> None:
    """保存用户的目标"""
    from src.utils.safe_io import safe_write_json
    goals["updated_at"] = datetime.now().isoformat()
    safe_write_json(_user_goals_file(user_id), goals)


def get_user_goals_for_prompt(user_id: str) -> str:
    """格式化用户的目标为 system_prompt 用的描述（自动过期 + 过滤已结束）"""
    goals = load_user_goals(user_id)

    # 过期清理
    if _expire_stale_goals(goals):
        save_user_goals(user_id, goals)

    active_statuses = ("未开始", "进行中")
    short_term = [g for g in (goals.get("short_term") or [])
                  if isinstance(g, dict) and g.get("progress") in active_statuses]
    long_term = [g for g in (goals.get("long_term") or [])
                 if isinstance(g, dict) and g.get("progress") in active_statuses]

    lines = []
    if short_term:
        lines.append("**短期目标（本周）**")
        for g in short_term[:5]:
            content = g.get("content", "")
            progress = g.get("progress", "进行中")
            if content:
                lines.append(f"- {content}（{progress}）")
        lines.append("")
    if long_term:
        lines.append("**长期目标**")
        for g in long_term[:3]:
            content = g.get("content", "")
            progress = g.get("progress", "未开始")
            if content:
                lines.append(f"- {content}（{progress}）")

    if not lines:
        return ""
    return "\n".join(lines).strip()


def set_user_goals_from_reflection(
    user_id: str,
    short_term: list[dict] | None = None,
    long_term: list[dict] | None = None,
) -> None:
    """由反思引擎调用：批量设置用户的目标"""
    goals = load_user_goals(user_id)
    if short_term is not None:
        goals["short_term"] = [_ensure_goal_item(g) for g in short_term if isinstance(g, dict) and g.get("content")]
    if long_term is not None:
        goals["long_term"] = [_ensure_goal_item(g) for g in long_term if isinstance(g, dict) and g.get("content")]
    save_user_goals(user_id, goals)
