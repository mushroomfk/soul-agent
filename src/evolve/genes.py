"""
基因知识层
管理 Gene（进化模式模板）、Capsule（成功胶囊）、EvolutionEvent（事件流）。
实现 Gene 生命周期状态机（active/dormant/archived）、生态清理、创建节流、复活机制。
"""

from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.config import MEMORY_DIR
from src.utils.logger import logger
from src.utils.safe_io import safe_write_json, safe_append_jsonl

EVOLUTION_DIR = MEMORY_DIR / "evolution"
GENES_FILE = EVOLUTION_DIR / "genes.json"
CAPSULES_FILE = EVOLUTION_DIR / "capsules.json"
EVENTS_FILE = EVOLUTION_DIR / "events.jsonl"

MAX_GENES_PER_WEEK = 3
DORMANCY_THRESHOLD_DAYS = 60
DORMANCY_TIMEOUT_DAYS = 90
MIN_USES_FOR_QUALITY_CHECK = 5
QUALITY_FLOOR = 0.2
MAX_CONSECUTIVE_FAILURES = 3
EVENTS_ROLLING_LIMIT = 500


# ── 9 个预置 Gene ──────────────────────────────

_PRESET_GENES: list[dict[str, Any]] = [
    {
        "id": "repair_tool_call", "label": "修复工具调用",
        "intent": "repair", "target": "tool",
        "prompt_template": "检查最近的工具调用失败，分析原因并调整工具使用策略。",
        "required_signals": ["error"], "boost_signals": ["tool_combo"],
    },
    {
        "id": "repair_conversation", "label": "修正不当表达",
        "intent": "repair", "target": "personality",
        "prompt_template": "反思回复中不恰当或引起用户不满的表达方式，调整沟通风格。",
        "required_signals": ["error"], "boost_signals": ["user_need"],
    },
    {
        "id": "optimize_opening", "label": "优化开场白",
        "intent": "optimize", "target": "personality",
        "prompt_template": "分析近期开场白的重复度，尝试更自然多样的打招呼方式。",
        "required_signals": ["pattern"], "boost_signals": ["success"],
    },
    {
        "id": "optimize_strategy", "label": "强化有效策略",
        "intent": "optimize", "target": "strategy",
        "prompt_template": "识别近期被用户认可的运营策略，提炼为可复用的规则。",
        "required_signals": ["success"], "boost_signals": ["pattern"],
    },
    {
        "id": "optimize_tool_combo", "label": "固化工具组合",
        "intent": "optimize", "target": "tool",
        "prompt_template": "将成功的工具调用组合记录为标准流程，下次类似场景直接复用。",
        "required_signals": ["tool_combo", "success"], "boost_signals": [],
    },
    {
        "id": "optimize_empathy", "label": "强化共情表达",
        "intent": "optimize", "target": "personality",
        "prompt_template": "在用户表达情绪时，先回应情绪再给建议，强化共情能力。",
        "required_signals": ["success"], "boost_signals": ["user_need"],
    },
    {
        "id": "innovate_content", "label": "探索内容方向",
        "intent": "innovate", "target": "strategy",
        "prompt_template": "当前策略可能已停滞，尝试全新的内容角度或运营思路。",
        "required_signals": ["stagnation"], "boost_signals": ["opportunity"],
    },
    {
        "id": "innovate_tool_usage", "label": "探索工具场景",
        "intent": "innovate", "target": "tool",
        "prompt_template": "用户有新需求但现有工具使用方式未覆盖，探索新的工具使用场景。",
        "required_signals": ["user_need"], "boost_signals": ["stagnation"],
    },
    {
        "id": "innovate_interaction", "label": "探索互动方式",
        "intent": "innovate", "target": "personality",
        "prompt_template": "尝试新的互动方式：更主动提问、分享观点、用比喻或故事来沟通。",
        "required_signals": ["stagnation"], "boost_signals": ["opportunity"],
    },
]


# ── Gene 管理 ──────────────────────────────────

def _ensure_dir() -> None:
    EVOLUTION_DIR.mkdir(parents=True, exist_ok=True)


def load_genes() -> list[dict[str, Any]]:
    """加载基因库，首次运行自动初始化预置 Gene"""
    _ensure_dir()
    if not GENES_FILE.exists():
        genes = _init_preset_genes()
        save_genes(genes)
        return genes
    try:
        data = json.loads(GENES_FILE.read_text(encoding="utf-8"))
        return data.get("genes", [])
    except Exception as e:
        logger.warning(f"基因库加载失败: {e}，重新初始化")
        genes = _init_preset_genes()
        save_genes(genes)
        return genes


def save_genes(genes: list[dict[str, Any]]) -> None:
    _ensure_dir()
    safe_write_json(GENES_FILE, {"genes": genes, "updated_at": datetime.now().isoformat()})


def _init_preset_genes() -> list[dict[str, Any]]:
    """初始化预置 Gene，填充默认字段"""
    now = datetime.now().isoformat()
    result = []
    for preset in _PRESET_GENES:
        gene = {
            **preset,
            "origin": "preset",
            "status": "active",
            "success_rate": 0.5,
            "use_count": 0,
            "recent_success": 0,
            "consecutive_failures": 0,
            "created_at": now,
            "last_used_at": now,
        }
        result.append(gene)
    return result


def get_gene_by_id(gene_id: str) -> dict[str, Any] | None:
    genes = load_genes()
    for g in genes:
        if g["id"] == gene_id:
            return g
    return None


def update_gene_after_use(gene_id: str, outcome: str) -> None:
    """
    使用后更新 Gene 统计。

    outcome: tentative_positive / negative / neutral
    """
    genes = load_genes()
    for g in genes:
        if g["id"] != gene_id:
            continue

        g["use_count"] = g.get("use_count", 0) + 1
        g["last_used_at"] = datetime.now().isoformat()

        # dormant 恢复为 active
        if g.get("status") == "dormant":
            g["status"] = "active"
            logger.info(f"Gene [{gene_id}] 从休眠恢复为活跃")

        if outcome == "negative":
            g["consecutive_failures"] = g.get("consecutive_failures", 0) + 1
        elif outcome in ("tentative_positive", "positive"):
            g["consecutive_failures"] = 0
            g["recent_success"] = min(g.get("recent_success", 0) + 1, 10)

        # 更新全局 success_rate（指数移动平均）
        old_rate = g.get("success_rate", 0.5)
        delta = 1.0 if outcome in ("tentative_positive", "positive") else (0.0 if outcome == "negative" else 0.5)
        alpha = 0.15
        g["success_rate"] = round(old_rate * (1 - alpha) + delta * alpha, 3)

        break

    save_genes(genes)


def refine_gene_outcome(gene_id: str, outcome: str) -> None:
    """
    P1 归因阶段：仅精炼 success_rate，不递增 use_count。
    避免与 P0 的 update_gene_after_use 双重计数。
    """
    genes = load_genes()
    for g in genes:
        if g["id"] != gene_id:
            continue

        old_rate = g.get("success_rate", 0.5)
        delta = 1.0 if outcome == "positive" else (0.0 if outcome == "negative" else 0.5)
        alpha = 0.2
        g["success_rate"] = round(old_rate * (1 - alpha) + delta * alpha, 3)

        if outcome == "negative":
            g["consecutive_failures"] = g.get("consecutive_failures", 0) + 1
        elif outcome == "positive":
            g["consecutive_failures"] = 0
            g["recent_success"] = min(g.get("recent_success", 0) + 1, 10)

        break

    save_genes(genes)


# ── Gene 自生成 ─────────────────────────────────

def create_gene(new_gene_data: dict[str, Any]) -> dict[str, Any] | None:
    """
    创建自生成 Gene。执行创建节流和防重复检查。
    返回创建的 Gene dict，或 None（被拦截）。
    """
    genes = load_genes()

    # 创建节流
    week_count = _count_genes_created_this_week(genes)
    if week_count >= MAX_GENES_PER_WEEK:
        logger.info(f"Gene 创建节流: 本周已创建 {week_count} 个，达上限")
        return None

    # 硬编码防重复：required_signals 完全相同
    new_required = set(new_gene_data.get("required_signals", []))
    for g in genes:
        if g.get("status") == "archived":
            continue
        existing_required = set(g.get("required_signals", []))
        if new_required == existing_required and new_required:
            logger.info(f"Gene 创建防重复: required_signals {new_required} 已存在于 [{g['id']}]")
            return None

    # 构建完整 Gene
    gene_id = f"self_{uuid.uuid4().hex[:8]}"
    now = datetime.now().isoformat()
    gene: dict[str, Any] = {
        "id": gene_id,
        "label": new_gene_data.get("label", "自生成基因"),
        "intent": new_gene_data.get("intent", "optimize"),
        "target": new_gene_data.get("target", "strategy"),
        "prompt_template": new_gene_data.get("prompt_template", ""),
        "required_signals": new_gene_data.get("required_signals", []),
        "boost_signals": new_gene_data.get("boost_signals", []),
        "origin": "self_created",
        "status": "active",
        "success_rate": 0.4,
        "use_count": 0,
        "recent_success": 0,
        "consecutive_failures": 0,
        "created_at": now,
        "last_used_at": now,
    }

    genes.append(gene)
    save_genes(genes)
    logger.info(f"自生成 Gene 创建: [{gene_id}] {gene['label']}")
    return gene


def _count_genes_created_this_week(genes: list[dict]) -> int:
    """统计本周（周一起算）自生成的 Gene 数量"""
    now = datetime.now()
    week_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    count = 0
    for g in genes:
        if g.get("origin") != "self_created":
            continue
        created = g.get("created_at", "")
        if created >= week_start.isoformat():
            count += 1
    return count


# ── Gene 复活 ──────────────────────────────────

def try_revive(signal_types: set[str]) -> dict[str, Any] | None:
    """
    当 active/dormant Gene 无匹配时，检查 archived Gene 是否能匹配。
    能匹配则复活并返回该 Gene，否则返回 None。
    """
    genes = load_genes()
    archived = [g for g in genes if g.get("status") == "archived"]
    if not archived:
        return None

    best = None
    best_score = -1.0

    for g in archived:
        required = set(g.get("required_signals", []))
        if not required:
            continue
        if required.issubset(signal_types):
            score = len(required)
            if score > best_score:
                best_score = score
                best = g

    if best:
        best["status"] = "active"
        best["consecutive_failures"] = 0
        best["last_used_at"] = datetime.now().isoformat()
        save_genes(genes)
        logger.info(f"Gene 复活: [{best['id']}] {best.get('label', '')}")
        return best
    return None


# ── Gene 生态清理 ───────────────────────────────

def lifecycle_cleanup() -> dict[str, int]:
    """
    周清理：执行 Gene 生命周期状态流转。
    返回 {archived: N, dormant: N, revived: N} 统计。
    """
    genes = load_genes()
    now = datetime.now()
    stats = {"archived": 0, "dormant": 0}

    for g in genes:
        status = g.get("status", "active")
        origin = g.get("origin", "preset")
        is_self_created = origin == "self_created"

        # 跳过已归档
        if status == "archived":
            continue

        # 质量淘汰（仅自生成）
        if is_self_created and status == "active":
            use_count = g.get("use_count", 0)
            recent_success = g.get("recent_success", 0)
            if use_count >= MIN_USES_FOR_QUALITY_CHECK:
                window = min(use_count, 10)
                rate = recent_success / window if window > 0 else 0
                if rate < QUALITY_FLOOR:
                    g["status"] = "archived"
                    stats["archived"] += 1
                    logger.info(f"Gene 质量淘汰: [{g['id']}] rate={rate:.2f}")
                    continue

        # 连败淘汰（仅自生成）
        if is_self_created and g.get("consecutive_failures", 0) >= MAX_CONSECUTIVE_FAILURES:
            g["status"] = "archived"
            stats["archived"] += 1
            logger.info(f"Gene 连败淘汰: [{g['id']}] failures={g['consecutive_failures']}")
            continue

        # 休眠降级（全部）
        last_used = g.get("last_used_at", "")
        if last_used and status == "active":
            try:
                last_dt = datetime.fromisoformat(last_used)
                if (now - last_dt).days > DORMANCY_THRESHOLD_DAYS:
                    g["status"] = "dormant"
                    stats["dormant"] += 1
                    logger.info(f"Gene 休眠降级: [{g['id']}] {(now - last_dt).days}天未使用")
            except (ValueError, TypeError):
                pass

        # 休眠超时归档（仅自生成）
        if is_self_created and status == "dormant" and last_used:
            try:
                last_dt = datetime.fromisoformat(last_used)
                total_days = (now - last_dt).days
                if total_days > DORMANCY_THRESHOLD_DAYS + DORMANCY_TIMEOUT_DAYS:
                    g["status"] = "archived"
                    stats["archived"] += 1
                    logger.info(f"Gene 休眠超时归档: [{g['id']}] {total_days}天")
            except (ValueError, TypeError):
                pass

    save_genes(genes)
    return stats


def get_gene_id_labels() -> list[dict[str, str]]:
    """返回所有 active Gene 的 id + label，用于注入自省 prompt 去重引导"""
    genes = load_genes()
    return [
        {"id": g["id"], "label": g.get("label", "")}
        for g in genes
        if g.get("status") in ("active", "dormant")
    ]


# ── EvolutionEvent 管理 ─────────────────────────

def record_event(event: dict[str, Any]) -> None:
    """追加一条 EvolutionEvent 到 events.jsonl"""
    _ensure_dir()
    if "id" not in event:
        event["id"] = f"evt_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"
    if "timestamp" not in event:
        event["timestamp"] = datetime.now().isoformat()
    safe_append_jsonl(EVENTS_FILE, event)


def load_recent_events(limit: int = 10) -> list[dict[str, Any]]:
    """加载最近 N 条 EvolutionEvent"""
    _ensure_dir()
    if not EVENTS_FILE.exists():
        return []
    try:
        lines = EVENTS_FILE.read_text(encoding="utf-8").strip().splitlines()
        events = []
        for line in lines[-limit:]:
            line = line.strip()
            if line:
                events.append(json.loads(line))
        return events
    except Exception as e:
        logger.warning(f"事件流加载失败: {e}")
        return []


def rolling_cleanup_events() -> int:
    """
    滚动裁剪 events.jsonl：保留最近 EVENTS_ROLLING_LIMIT 条，旧的归档。
    返回归档条数。
    """
    _ensure_dir()
    if not EVENTS_FILE.exists():
        return 0

    try:
        lines = EVENTS_FILE.read_text(encoding="utf-8").strip().splitlines()
    except Exception:
        return 0

    if len(lines) <= EVENTS_ROLLING_LIMIT:
        return 0

    keep = lines[-EVENTS_ROLLING_LIMIT:]
    archive_lines = lines[:-EVENTS_ROLLING_LIMIT]

    # 归档到 archive/YYYY-MM.jsonl
    archive_dir = EVOLUTION_DIR / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    month_key = datetime.now().strftime("%Y-%m")
    archive_file = archive_dir / f"{month_key}.jsonl"

    with open(archive_file, "a", encoding="utf-8") as f:
        for line in archive_lines:
            f.write(line.strip() + "\n")

    # 覆写保留部分
    from src.utils.safe_io import safe_write_text
    safe_write_text(EVENTS_FILE, "\n".join(keep) + "\n")

    logger.info(f"事件流裁剪: 归档 {len(archive_lines)} 条到 {archive_file.name}")
    return len(archive_lines)


# ── Capsule 管理 ────────────────────────────────

def load_capsules() -> list[dict[str, Any]]:
    _ensure_dir()
    if not CAPSULES_FILE.exists():
        return []
    try:
        return json.loads(CAPSULES_FILE.read_text(encoding="utf-8")).get("capsules", [])
    except Exception:
        return []


def save_capsule(capsule: dict[str, Any]) -> None:
    capsules = load_capsules()
    capsules.append(capsule)
    _ensure_dir()
    safe_write_json(CAPSULES_FILE, {"capsules": capsules})


def get_capsule_for_gene(gene_id: str) -> dict[str, Any] | None:
    """获取指定 Gene 最近的 Capsule（经验参考）"""
    capsules = load_capsules()
    matched = [c for c in capsules if c.get("gene_id") == gene_id]
    return matched[-1] if matched else None


# ── 匹配得分 ───────────────────────────────────

def compute_gene_score(gene: dict[str, Any], signal_types: set[str]) -> float:
    """
    计算 Gene 的匹配得分。
    required_signals 全命中才匹配，boost_signals 每命中加 0.1。
    """
    required = set(gene.get("required_signals", []))
    if not required.issubset(signal_types):
        return -1.0

    boost = set(gene.get("boost_signals", []))
    boost_score = sum(0.1 for b in boost if b in signal_types)

    use_count = gene.get("use_count", 0)
    success_rate = gene.get("success_rate", 0.5)
    newness_bonus = 0.3 if use_count == 0 else 0.0

    score = success_rate * math.log(use_count + 1) + boost_score + newness_bonus

    # dormant 降权
    if gene.get("status") == "dormant":
        score *= 0.5

    return round(score, 4)
