"""
心智状态存储
统一管理 memory/mind_state.json，存储情绪、心理模式、目标。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from src.config import memory_config, get_user_dir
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
        # 当前默认推送目标（最后一次活跃用户）
        "target_sender_id": "",
        # 多目标推送状态（按 sender_id 隔离）
        # sender_id -> {chat_id, date, count_today, last_at, last_conversation_at}
        "targets": {},
    },
}


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except Exception:
        return default


def _normalize_outreach_dict(raw: Any) -> dict[str, Any]:
    """
    兼容旧版 outreach 结构，统一补齐并清洗字段。
    """
    if not isinstance(raw, dict):
        raw = {}

    o = {
        "date": str(raw.get("date") or ""),
        "count_today": _safe_int(raw.get("count_today"), 0),
        "last_at": str(raw.get("last_at") or ""),
        "last_conversation_at": str(raw.get("last_conversation_at") or ""),
        "chat_id": str(raw.get("chat_id") or ""),
        "target_sender_id": str(raw.get("target_sender_id") or ""),
        "targets": {},
    }

    targets = raw.get("targets")
    if isinstance(targets, dict):
        for sid, rec in targets.items():
            sender_id = str(sid or "").strip()
            if not sender_id or not isinstance(rec, dict):
                continue
            o["targets"][sender_id] = {
                "chat_id": str(rec.get("chat_id") or ""),
                "date": str(rec.get("date") or ""),
                "count_today": _safe_int(rec.get("count_today"), 0),
                "last_at": str(rec.get("last_at") or ""),
                "last_conversation_at": str(rec.get("last_conversation_at") or ""),
            }
    return o


def _default_target_record(chat_id: str = "") -> dict[str, Any]:
    return {
        "chat_id": chat_id,
        "date": "",
        "count_today": 0,
        "last_at": "",
        "last_conversation_at": "",
    }


def _legacy_target_seed(outreach: dict[str, Any]) -> dict[str, Any]:
    """
    兼容旧全局 outreach 字段：在目标记录缺失时，用全局字段作为初始值。
    """
    return {
        "chat_id": str(outreach.get("chat_id") or ""),
        "date": str(outreach.get("date") or ""),
        "count_today": _safe_int(outreach.get("count_today"), 0),
        "last_at": str(outreach.get("last_at") or ""),
        "last_conversation_at": str(outreach.get("last_conversation_at") or ""),
    }


def _has_any_target(outreach: dict[str, Any]) -> bool:
    targets = outreach.get("targets")
    return isinstance(targets, dict) and len(targets) > 0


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
        data["outreach"] = _normalize_outreach_dict(data["outreach"])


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
                state[key] = json.loads(json.dumps(DEFAULT_STATE[key]))
        _ensure_updated_at(state)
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
    """获取全局情绪（仅用于 soul_weight 等全局操作，聊天请用 get_user_emotion）"""
    return load_mind_state().get("emotion", DEFAULT_STATE["emotion"])


# ── per-user 情绪（用户间互不影响） ──────────────────


def _user_emotion_file(user_id: str) -> Path:
    """获取用户专属情绪文件路径"""
    return get_user_dir(user_id) / "emotion.json"


def update_user_emotion(
    user_id: str, primary: str, intensity: float = 0.6, secondary: str = "calm",
) -> None:
    """更新指定用户的情绪状态（per-user 隔离，不影响其他用户）"""
    if not user_id:
        return
    emotion_data = {
        "primary": primary,
        "intensity": max(0.0, min(1.0, intensity)),
        "secondary": secondary,
        "updated_at": datetime.now().isoformat(),
    }
    try:
        from src.utils.safe_io import safe_write_json
        safe_write_json(_user_emotion_file(user_id), emotion_data)
    except Exception as e:
        logger.warning(f"保存用户情绪失败 (user={user_id}): {e}")


def get_user_emotion(user_id: str) -> dict[str, Any]:
    """获取指定用户的情绪（per-user 隔离）。不存在则返回默认"""
    if not user_id:
        return DEFAULT_STATE["emotion"].copy()
    path = _user_emotion_file(user_id)
    if not path.exists():
        return DEFAULT_STATE["emotion"].copy()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data
    except Exception:
        return DEFAULT_STATE["emotion"].copy()


def get_mode() -> dict[str, Any]:
    """获取当前心理模式"""
    return load_mind_state().get("mode", DEFAULT_STATE["mode"])


def get_goals() -> dict[str, Any]:
    """获取当前目标"""
    return load_mind_state().get("goals", DEFAULT_STATE["goals"])


def get_outreach() -> dict[str, Any]:
    """获取触达状态：date（今日日期 YYYY-MM-DD）、count_today、last_at（ISO 时间）"""
    state = load_mind_state()
    return _normalize_outreach_dict(state.get("outreach", DEFAULT_STATE.get("outreach", {})))


def get_outreach_target(sender_id: str) -> dict[str, Any]:
    """获取指定 sender 的触达状态（不存在则返回空模板）"""
    sid = (sender_id or "").strip()
    if not sid:
        return _default_target_record("")
    o = get_outreach()
    rec = o.get("targets", {}).get(sid)
    if isinstance(rec, dict):
        return _default_target_record(str(rec.get("chat_id") or "")) | {
            "chat_id": str(rec.get("chat_id") or ""),
            "date": str(rec.get("date") or ""),
            "count_today": _safe_int(rec.get("count_today"), 0),
            "last_at": str(rec.get("last_at") or ""),
            "last_conversation_at": str(rec.get("last_conversation_at") or ""),
        }
    # 兼容旧版：targets 不存在时，回落到全局字段，避免升级后冷却/沉默时长丢失。
    if not _has_any_target(o):
        legacy = _legacy_target_seed(o)
        if any(
            [
                legacy.get("chat_id"),
                legacy.get("date"),
                legacy.get("last_at"),
                legacy.get("last_conversation_at"),
                _safe_int(legacy.get("count_today"), 0) > 0,
            ]
        ):
            return _default_target_record(str(legacy.get("chat_id") or "")) | legacy
    return _default_target_record("")


def get_outreach_sender_id() -> str:
    """获取默认推送目标 sender_id（最近活跃用户）"""
    o = get_outreach()
    sid = (o.get("target_sender_id") or "").strip()
    if sid:
        return sid
    targets = o.get("targets")
    if isinstance(targets, dict):
        for k in targets.keys():
            kk = str(k or "").strip()
            if kk:
                return kk
    return ""


def record_outreach(sender_id: str | None = None) -> None:
    """记录一次主动触达：支持按 sender_id 隔离计数与冷却"""
    from datetime import date

    state = load_mind_state()
    o = _normalize_outreach_dict(state.get("outreach", {}))
    today = date.today().isoformat()

    # 兼容旧全局字段
    if o.get("date") != today:
        o["date"] = today
        o["count_today"] = 0
    o["count_today"] = o.get("count_today", 0) + 1
    o["last_at"] = datetime.now().isoformat()

    sid = (sender_id or o.get("target_sender_id") or "").strip()
    if sid:
        targets = o.setdefault("targets", {})
        rec = targets.get(sid) if isinstance(targets, dict) else None
        if not isinstance(rec, dict):
            rec = _legacy_target_seed(o) if not _has_any_target(o) else _default_target_record("")
        if rec.get("date") != today:
            rec["date"] = today
            rec["count_today"] = 0
        rec["count_today"] = _safe_int(rec.get("count_today"), 0) + 1
        rec["last_at"] = datetime.now().isoformat()
        targets[sid] = rec
        o["target_sender_id"] = sid

    state["outreach"] = o
    save_mind_state(state)
    logger.debug(f"触达已记录: 今日 {o['count_today']} 次")


def set_last_conversation_at(
    sender_id: str | None = None,
    chat_id: str | None = None,
) -> None:
    """用户刚完成一次对话时调用，用于触达逻辑中「30 分钟内不打扰」判断"""
    state = load_mind_state()
    o = _normalize_outreach_dict(state.get("outreach", {}))
    now = datetime.now().isoformat()
    o["last_conversation_at"] = now

    sid = (sender_id or "").strip()
    cid = (chat_id or "").strip()
    if cid:
        o["chat_id"] = cid
    if sid:
        o["target_sender_id"] = sid
        targets = o.setdefault("targets", {})
        rec = targets.get(sid) if isinstance(targets, dict) else None
        if not isinstance(rec, dict):
            rec = _legacy_target_seed(o) if not _has_any_target(o) else _default_target_record("")
        rec["last_conversation_at"] = now
        if cid:
            rec["chat_id"] = cid
        targets[sid] = rec

    state["outreach"] = o
    save_mind_state(state)


def get_outreach_chat_id(sender_id: str | None = None) -> str:
    """获取持久化推送目标 chat_id（可按 sender 查询）"""
    sid = (sender_id or "").strip()
    if sid:
        return (get_outreach_target(sid).get("chat_id") or "").strip()

    o = get_outreach()
    target_sid = (o.get("target_sender_id") or "").strip()
    if target_sid:
        target_chat = get_outreach_target(target_sid).get("chat_id") or ""
        if target_chat:
            return target_chat.strip()
    return (o.get("chat_id") or "").strip()


def set_outreach_chat_id(chat_id: str, sender_id: str | None = None) -> None:
    """持久化推送目标 chat_id 到 mind_state.json（支持按 sender 隔离）"""
    if not (chat_id and chat_id.strip()):
        return
    state = load_mind_state()
    o = _normalize_outreach_dict(state.get("outreach", {}))
    cid = chat_id.strip()
    o["chat_id"] = cid

    sid = (sender_id or o.get("target_sender_id") or "").strip()
    if sid:
        o["target_sender_id"] = sid
        targets = o.setdefault("targets", {})
        rec = targets.get(sid) if isinstance(targets, dict) else None
        if not isinstance(rec, dict):
            rec = _legacy_target_seed(o) if not _has_any_target(o) else _default_target_record("")
        rec["chat_id"] = cid
        targets[sid] = rec

    state["outreach"] = o
    save_mind_state(state)
