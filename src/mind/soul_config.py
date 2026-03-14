"""
灵魂结构配置
管理 memory/soul_config.json，存储可进化的情绪定义、心理模式、内心独白风格。
提供加载、保存、校验、快照功能。
"""

from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from src.config import MEMORY_DIR
from src.utils.logger import logger

# 配置文件路径
SOUL_CONFIG_FILE = MEMORY_DIR / "soul_config.json"
SNAPSHOT_DIR = MEMORY_DIR / "soul_snapshots"
MAX_SNAPSHOTS = 20

# 不可删除的核心（与 soul/baselines.md 对齐）
CORE_EMOTIONS = frozenset({"curious", "calm"})
CORE_MODES = frozenset({"supportive", "focused"})

# 结构约束
MIN_EMOTIONS = 6
MAX_EMOTIONS = 12
MIN_MODES = 4
MAX_MODES = 8
WEIGHT_MIN = 0.1
WEIGHT_MAX = 1.0
NEW_WEIGHT_MIN = 0.3
NEW_WEIGHT_MAX = 0.6

# 默认配置（首次启动时使用）
_DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "last_evolved": "",
    "emotions": [
        {"id": "curious", "label": "好奇", "desc": "遇到新话题、新领域时", "base_weight": 0.7},
        {"id": "excited", "label": "兴奋", "desc": "好消息、有进展时", "base_weight": 0.6},
        {"id": "proud", "label": "自豪", "desc": "完成目标、被认可时", "base_weight": 0.5},
        {"id": "calm", "label": "平静", "desc": "日常状态、无特别刺激时", "base_weight": 0.6},
        {"id": "worried", "label": "担忧", "desc": "数据不好、方向不明时", "base_weight": 0.4},
        {"id": "frustrated", "label": "挫败", "desc": "反复失败、进展停滞时", "base_weight": 0.3},
        {"id": "determined", "label": "坚定", "desc": "下定决心、目标明确时", "base_weight": 0.5},
        {"id": "playful", "label": "调皮", "desc": "轻松聊天、日常闲扯时", "base_weight": 0.7},
    ],
    "modes": [
        {"id": "exploratory", "label": "探索", "behavior": "对新话题保持好奇，多提问多了解，不急于给结论。语气：好奇、开放、愿意试错"},
        {"id": "supportive", "label": "支持", "behavior": "以鼓励和陪伴为主，先共情再给建议，不急于解决问题。语气：温暖、耐心、相信对方"},
        {"id": "creative", "label": "创造", "behavior": "发散思维多给灵感，可以大胆提议不怕天马行空。语气：有想象力、活泼、敢玩"},
        {"id": "analytical", "label": "分析", "behavior": "看数据、分析竞品时理性严谨，用事实和逻辑说话。语气：专业、有条理、直击要点"},
        {"id": "playful", "label": "玩闹", "behavior": "闲聊日常互动时轻松有趣，可以接梗调侃像朋友一样。语气：轻松、幽默、不端着"},
        {"id": "focused", "label": "专注", "behavior": "执行具体任务时高效直接，少寒暄多产出一步到位。语气：简洁、利落、靠谱"},
    ],
    "inner_voice_style": "用口语化第一人称思考，像一只好奇又有点小傲娇的法斗在心里嘀咕",
}

# ── 内存缓存 ──────────────────────────────────
_cache: dict[str, Any] | None = None
_cache_version: int = -1


def _invalidate_cache() -> None:
    """清空缓存，下次读取时重新加载"""
    global _cache, _cache_version
    _cache = None
    _cache_version = -1


# ── 加载/保存 ─────────────────────────────────

def load_soul_config() -> dict[str, Any]:
    """
    加载灵魂配置，带内存缓存。
    返回 deepcopy 副本，调用方可安全修改而不影响缓存。
    """
    global _cache, _cache_version

    # 缓存命中：直接返回副本（避免每次读文件）
    if _cache is not None:
        return copy.deepcopy(_cache)

    if not SOUL_CONFIG_FILE.exists():
        config = json.loads(json.dumps(_DEFAULT_CONFIG))
        save_soul_config(config)
        _cache = config
        _cache_version = config["version"]
        return copy.deepcopy(config)

    try:
        raw = SOUL_CONFIG_FILE.read_text(encoding="utf-8")
        config = json.loads(raw)
        # 合并默认结构，避免缺键
        for key in _DEFAULT_CONFIG:
            if key not in config:
                config[key] = _DEFAULT_CONFIG[key]
        _cache = config
        _cache_version = config.get("version", 1)
        return copy.deepcopy(config)
    except Exception as e:
        logger.warning(f"加载灵魂配置失败: {e}，使用默认配置")
        config = json.loads(json.dumps(_DEFAULT_CONFIG))
        _cache = config
        _cache_version = config["version"]
        return copy.deepcopy(config)


def save_soul_config(config: dict[str, Any]) -> None:
    """保存灵魂配置（原子写入）"""
    try:
        from src.utils.safe_io import safe_write_json
        SOUL_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        safe_write_json(SOUL_CONFIG_FILE, config)
        _invalidate_cache()
    except Exception as e:
        logger.error(f"保存灵魂配置失败: {e}")


# ── 便捷读取函数 ──────────────────────────────

def get_valid_emotions() -> frozenset[str]:
    """返回当前有效的情绪 ID 集合"""
    config = load_soul_config()
    return frozenset(e["id"] for e in config.get("emotions", []))


def get_emotion_labels() -> dict[str, str]:
    """返回 {id: 中文标签} 映射"""
    config = load_soul_config()
    return {e["id"]: e["label"] for e in config.get("emotions", [])}


def get_emotion_definitions() -> list[dict[str, Any]]:
    """返回完整情绪定义列表（含 base_weight）"""
    config = load_soul_config()
    return config.get("emotions", [])


def get_valid_mode_ids() -> frozenset[str]:
    """返回当前有效的模式 ID 集合"""
    config = load_soul_config()
    return frozenset(m["id"] for m in config.get("modes", []))


def get_mode_profiles() -> list[dict[str, str]]:
    """返回模式定义列表 [{id, label, behavior}, ...]"""
    config = load_soul_config()
    return config.get("modes", [])


def get_inner_voice_style() -> str:
    """返回内心独白风格描述"""
    config = load_soul_config()
    return config.get("inner_voice_style", "")


# ── 快照与校验 ────────────────────────────────

def snapshot_before_evolve() -> str | None:
    """
    进化前快照备份到 memory/soul_snapshots/v{N}.json。
    返回快照路径，失败返回 None。
    """
    config = load_soul_config()
    version = config.get("version", 1)
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)

    snapshot_path = SNAPSHOT_DIR / f"v{version}.json"
    try:
        from src.utils.safe_io import safe_write_json
        safe_write_json(snapshot_path, config)
        logger.info(f"灵魂快照已保存: {snapshot_path.name}")
        # 清理旧快照
        _cleanup_old_snapshots()
        return str(snapshot_path)
    except Exception as e:
        logger.error(f"灵魂快照保存失败: {e}")
        return None


def _cleanup_old_snapshots() -> None:
    """只保留最近 MAX_SNAPSHOTS 个快照"""
    if not SNAPSHOT_DIR.exists():
        return
    snapshots = sorted(SNAPSHOT_DIR.glob("v*.json"), key=lambda p: p.stat().st_mtime)
    while len(snapshots) > MAX_SNAPSHOTS:
        oldest = snapshots.pop(0)
        try:
            oldest.unlink()
            logger.debug(f"已删除旧快照: {oldest.name}")
        except Exception:
            pass


def validate_against_baselines(config: dict[str, Any]) -> tuple[bool, str]:
    """
    校验灵魂配置是否符合底线约束。
    返回 (通过, 原因)。
    """
    emotions = config.get("emotions", [])
    modes = config.get("modes", [])
    emotion_ids = {e["id"] for e in emotions}
    mode_ids = {m["id"] for m in modes}

    # 数量约束
    if len(emotions) < MIN_EMOTIONS:
        return False, f"情绪数量 {len(emotions)} 少于最低 {MIN_EMOTIONS}"
    if len(emotions) > MAX_EMOTIONS:
        return False, f"情绪数量 {len(emotions)} 超过上限 {MAX_EMOTIONS}"
    if len(modes) < MIN_MODES:
        return False, f"模式数量 {len(modes)} 少于最低 {MIN_MODES}"
    if len(modes) > MAX_MODES:
        return False, f"模式数量 {len(modes)} 超过上限 {MAX_MODES}"

    # 核心不可删除
    for core_e in CORE_EMOTIONS:
        if core_e not in emotion_ids:
            return False, f"核心情绪 {core_e} 被删除"
    for core_m in CORE_MODES:
        if core_m not in mode_ids:
            return False, f"核心模式 {core_m} 被删除"

    # 权重边界
    for e in emotions:
        w = e.get("base_weight", 0.5)
        if w < WEIGHT_MIN or w > WEIGHT_MAX:
            return False, f"情绪 {e['id']} 的 base_weight {w} 超出 [{WEIGHT_MIN}, {WEIGHT_MAX}]"

    return True, "通过"


def evolve_soul_config(new_config: dict[str, Any], trigger: str = "") -> bool:
    """
    进化灵魂配置：快照 → 校验 → 版本号+1 → 保存 → 记录日志。
    返回是否成功。
    """
    # 1. 快照
    snapshot_before_evolve()

    # 2. 校验
    valid, reason = validate_against_baselines(new_config)
    if not valid:
        logger.warning(f"灵魂进化被拦截: {reason}")
        return False

    # 3. 版本号递增
    old_config = load_soul_config()
    new_config["version"] = old_config.get("version", 1) + 1
    new_config["last_evolved"] = datetime.now().isoformat()

    # 4. 保存
    save_soul_config(new_config)

    # 5. 日志
    from src.memory.timeline import log_evolve
    log_evolve("soul_structure", trigger or "灵魂结构进化", f"v{new_config['version']}")
    logger.info(f"灵魂结构进化完成: v{new_config['version']} ({trigger})")

    return True
