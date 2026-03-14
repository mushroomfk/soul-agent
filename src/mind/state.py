"""
心智状态存储
统一管理 memory/mind_state.json，存储情绪、心理模式、目标。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from src.config import memory_config
from src.utils.logger import logger

# 心智状态文件路径
MIND_STATE_FILE = memory_config.memory_file.parent / "mind_state.json"

# 默认心智状态
DEFAULT_STATE: dict[str, Any] = {
    "emotion": {
        "primary": "curious",
        "intensity": 0.6,
        "secondary": "calm",
        "updated_at": "",
    },
    "mode": {
        "current": "exploratory",
        "reason": "刚开始运营，需要探索方向",
        "updated_at": "",
    },
    "goals": {
        "short_term": [],
        "long_term": [],
        "updated_at": "",
    },
    "outreach": {
        "date": "",
        "count_today": 0,
        "last_at": "",
        "last_conversation_at": "",
        "chat_id": "",
    },
}


def _ensure_updated_at(data: dict) -> None:
    """为各区块补全 updated_at"""
    now = datetime.now().isoformat()
    if "emotion" in data and not data["emotion"].get("updated_at"):
        data["emotion"]["updated_at"] = now
    if "mode" in data and not data["mode"].get("updated_at"):
        data["mode"]["updated_at"] = now
    if "goals" in data and not data["goals"].get("updated_at"):
        data["goals"]["updated_at"] = now
    if "outreach" in data:
        o = data["outreach"]
        if "date" not in o:
            o["date"] = ""
        if "count_today" not in o:
            o["count_today"] = 0
        if "last_at" not in o:
            o["last_at"] = ""
        if "last_conversation_at" not in o:
            o["last_conversation_at"] = ""
        if "chat_id" not in o:
            o["chat_id"] = ""


def load_mind_state() -> dict[str, Any]:
    """加载心智状态，不存在则返回默认并写入文件"""
    if not MIND_STATE_FILE.exists():
        state = json.loads(json.dumps(DEFAULT_STATE))
        _ensure_updated_at(state)
        save_mind_state(state)
        return state

    try:
        raw = MIND_STATE_FILE.read_text(encoding="utf-8")
        state = json.loads(raw)
        # 合并默认结构，避免缺键
        for key in DEFAULT_STATE:
            if key not in state:
                state[key] = DEFAULT_STATE[key]
        return state
    except Exception as e:
        logger.warning(f"加载心智状态失败: {e}，使用默认状态")
        state = json.loads(json.dumps(DEFAULT_STATE))
        _ensure_updated_at(state)
        return state


def save_mind_state(state: dict[str, Any]) -> None:
    """保存心智状态到 JSON 文件"""
    try:
        from src.utils.safe_io import safe_write_json
        safe_write_json(MIND_STATE_FILE, state)
    except Exception as e:
        logger.error(f"保存心智状态失败: {e}")


def update_emotion(primary: str, intensity: float = 0.6, secondary: str = "calm") -> None:
    """更新情绪状态"""
    state = load_mind_state()
    state["emotion"] = {
        "primary": primary,
        "intensity": max(0.0, min(1.0, intensity)),
        "secondary": secondary,
        "updated_at": datetime.now().isoformat(),
    }
    save_mind_state(state)
    logger.debug(f"情绪已更新: {primary} ({intensity})")


def update_mode(current: str, reason: str = "") -> None:
    """更新心理模式"""
    state = load_mind_state()
    state["mode"] = {
        "current": current,
        "reason": reason or state["mode"].get("reason", ""),
        "updated_at": datetime.now().isoformat(),
    }
    save_mind_state(state)
    logger.debug(f"心理模式已更新: {current}")


def update_goals(short_term: list[dict] | None = None, long_term: list[dict] | None = None) -> None:
    """更新目标列表。传入 None 表示不修改该列表"""
    state = load_mind_state()
    goals = state.get("goals", DEFAULT_STATE["goals"].copy())
    if short_term is not None:
        goals["short_term"] = short_term
    if long_term is not None:
        goals["long_term"] = long_term
    goals["updated_at"] = datetime.now().isoformat()
    state["goals"] = goals
    save_mind_state(state)
    logger.debug("目标已更新")


def get_emotion() -> dict[str, Any]:
    """获取当前情绪"""
    return load_mind_state().get("emotion", DEFAULT_STATE["emotion"])


def get_mode() -> dict[str, Any]:
    """获取当前心理模式"""
    return load_mind_state().get("mode", DEFAULT_STATE["mode"])


def get_goals() -> dict[str, Any]:
    """获取当前目标"""
    return load_mind_state().get("goals", DEFAULT_STATE["goals"])


def get_outreach() -> dict[str, Any]:
    """获取触达状态：date（今日日期 YYYY-MM-DD）、count_today、last_at（ISO 时间）"""
    state = load_mind_state()
    return state.get("outreach", DEFAULT_STATE.get("outreach", {"date": "", "count_today": 0, "last_at": ""}))


def record_outreach() -> None:
    """记录一次主动触达：今日计数+1，更新 last_at；若跨天则重置 count_today"""
    from datetime import date
    state = load_mind_state()
    o = state.get("outreach", {"date": "", "count_today": 0, "last_at": ""})
    today = date.today().isoformat()
    if o.get("date") != today:
        o["date"] = today
        o["count_today"] = 0
    o["count_today"] = o.get("count_today", 0) + 1
    o["last_at"] = datetime.now().isoformat()
    state["outreach"] = o
    save_mind_state(state)
    logger.debug(f"触达已记录: 今日 {o['count_today']} 次")


def set_last_conversation_at() -> None:
    """用户刚完成一次对话时调用，用于触达逻辑中「30 分钟内不打扰」判断"""
    state = load_mind_state()
    o = state.get("outreach", {"date": "", "count_today": 0, "last_at": "", "last_conversation_at": "", "chat_id": ""})
    o["last_conversation_at"] = datetime.now().isoformat()
    state["outreach"] = o
    save_mind_state(state)


def get_outreach_chat_id() -> str:
    """获取持久化的推送目标 chat_id（Bot 重启后恢复用）"""
    o = get_outreach()
    return (o.get("chat_id") or "").strip()


def set_outreach_chat_id(chat_id: str) -> None:
    """持久化推送目标 chat_id 到 mind_state.json"""
    if not (chat_id and chat_id.strip()):
        return
    state = load_mind_state()
    o = state.get("outreach", DEFAULT_STATE.get("outreach", {}).copy())
    o["chat_id"] = chat_id.strip()
    state["outreach"] = o
    save_mind_state(state)
