"""
变异决策层
根据信号选择进化策略和匹配 Gene。
实现自适应进化频率、置信度分级、断路器、Gene 复活集成。
"""

from __future__ import annotations

from typing import Any

from src.evolve.genes import (
    load_genes,
    compute_gene_score,
    try_revive,
)
from src.utils.logger import logger


# ── 策略预设（repair/harden/balanced/innovate）权重 ──
# 每档 intent 权重: {repair: x, optimize: y, innovate: z}
STRATEGY_PRESETS: dict[str, dict[str, float]] = {
    "repair":    {"repair": 0.7, "optimize": 0.2, "innovate": 0.1},
    "harden":    {"repair": 0.3, "optimize": 0.5, "innovate": 0.2},
    "balanced":  {"repair": 0.2, "optimize": 0.5, "innovate": 0.3},
    "innovate":  {"repair": 0.1, "optimize": 0.3, "innovate": 0.6},
}


def compute_evolve_interval(recent_signals: list[dict]) -> int:
    """
    根据信号紧急度动态计算进化间隔（轮数）。
    紧急时更频繁，稳定时降频。
    """
    recent_5 = recent_signals[-5:] if recent_signals else []
    recent_10 = recent_signals[-10:] if recent_signals else []

    urgent_count = sum(1 for s in recent_5 if s.get("type") == "urgent")
    error_count = sum(1 for s in recent_10 if s.get("type") == "error")

    if urgent_count >= 1:
        return 1
    if error_count >= 3:
        return 2
    if error_count >= 1:
        return 3
    return 5


def select_strategy(recent_signals: list[dict]) -> str:
    """
    根据信号分布选择策略预设。
    error 多 -> repair; 无 error 且 success 少 -> innovate; 其他 -> balanced。
    """
    recent = recent_signals[-20:] if recent_signals else []
    if not recent:
        return "balanced"

    error_count = sum(1 for s in recent if s.get("type") == "error")
    success_count = sum(1 for s in recent if s.get("type") == "success")
    stagnation_count = sum(1 for s in recent if s.get("type") == "stagnation")

    error_ratio = error_count / len(recent) if recent else 0
    success_ratio = success_count / len(recent) if recent else 0

    if error_ratio > 0.3:
        return "repair"
    if error_ratio > 0.15:
        return "harden"
    if stagnation_count >= 2 or (success_ratio < 0.1 and len(recent) >= 10):
        return "innovate"
    return "balanced"


def decide(
    recent_signals: list[dict],
    circuit_breaker: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, float, str]:
    """
    核心决策：根据信号选择最佳 Gene 和置信度。

    返回: (matched_gene, confidence, strategy)
        matched_gene: 匹配的 Gene dict，或 None
        confidence: 0.0-1.0
        strategy: 使用的策略预设名
    """
    # 选择策略
    strategy = select_strategy(recent_signals)

    # 断路器：连续 3 次同 gene + negative -> 强制 innovate
    if circuit_breaker:
        gene_id = circuit_breaker.get("last_gene_id", "")
        neg_streak = circuit_breaker.get("negative_streak", 0)
        if gene_id and neg_streak >= 3:
            strategy = "innovate"
            logger.info(f"断路器触发: gene={gene_id} 连续 {neg_streak} 次 negative -> 强制 innovate")

    # 提取当前信号类型集合
    signal_types = {s.get("type", "") for s in recent_signals[-10:]} if recent_signals else set()

    # 加载 Gene 并匹配
    genes = load_genes()
    strategy_weights = STRATEGY_PRESETS.get(strategy, STRATEGY_PRESETS["balanced"])

    candidates: list[tuple[dict, float]] = []
    for g in genes:
        if g.get("status") == "archived":
            continue

        base_score = compute_gene_score(g, signal_types)
        if base_score < 0:
            continue

        # 策略权重加成
        intent = g.get("intent", "optimize")
        weight = strategy_weights.get(intent, 0.2)
        final_score = base_score + weight

        candidates.append((g, final_score))

    # 如果没有匹配，尝试复活 archived Gene
    if not candidates and signal_types:
        revived = try_revive(signal_types)
        if revived:
            score = compute_gene_score(revived, signal_types)
            if score >= 0:
                weight = strategy_weights.get(revived.get("intent", "optimize"), 0.2)
                candidates.append((revived, score + weight))
                logger.info(f"复活 Gene 参与匹配: [{revived['id']}]")

    if not candidates:
        return None, 0.0, strategy

    # 选择得分最高的
    candidates.sort(key=lambda x: x[1], reverse=True)
    best_gene, best_score = candidates[0]

    # 计算置信度
    confidence = _compute_confidence(best_gene)

    return best_gene, confidence, strategy


def _compute_confidence(gene: dict[str, Any]) -> float:
    """
    根据 Gene 的 success_rate 和 use_count 计算置信度。
    置信度决定允许变更的范围（单维 vs 多维）。
    """
    success_rate = gene.get("success_rate", 0.5)
    use_count = gene.get("use_count", 0)

    if use_count < 3 or success_rate < 0.5:
        return round(min(success_rate, 0.45), 2)
    if success_rate > 0.8 and use_count > 5:
        return round(min(success_rate, 0.95), 2)
    return round(success_rate, 2)


def get_confidence_instruction(confidence: float) -> str:
    """根据置信度返回注入自省 prompt 的指令"""
    if confidence > 0.8:
        return "你对这类进化很有经验（成功率 > 80%），可以同时提出最多 2 个维度的变更建议。"
    if confidence < 0.5:
        return "这类进化经验较少，请保守行事，只修改一个维度，小幅调整。"
    return ""
