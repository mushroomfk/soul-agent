"""
心理模式状态机
从 soul_config.json 动态读取模式定义及行为描述，转换由内心独白 suggested_mode 决定。
"""

from __future__ import annotations

from src.mind.soul_config import get_valid_mode_ids, get_mode_profiles
from src.mind.state import get_mode, update_mode


def get_mode_profile(mode_id: str) -> dict[str, str] | None:
    """根据 mode_id 获取模式配置 {id, label, behavior}"""
    for p in get_mode_profiles():
        if p["id"] == mode_id:
            return p
    return None


def get_current_mode_id() -> str:
    """获取当前心理模式 ID"""
    return get_mode().get("current", "exploratory")


def get_current_mode_behavior() -> str:
    """获取当前模式的行为描述（用于注入 system_prompt）"""
    mode_id = get_current_mode_id()
    profile = get_mode_profile(mode_id)
    if profile:
        label = profile["label"]
        behavior = profile["behavior"]
        return f"## 当前心理模式：{label}\n\n当前处于「{label}」模式。\n{behavior}"
    return ""


def apply_mode(suggested_mode: str, reason: str = "") -> None:
    """
    应用心理模式切换。
    suggested_mode 来自内心独白；若不在合法列表中则忽略。
    """
    valid_modes = get_valid_mode_ids()
    if suggested_mode and suggested_mode in valid_modes:
        update_mode(suggested_mode, reason or f"由内心独白建议切换为 {suggested_mode}")
