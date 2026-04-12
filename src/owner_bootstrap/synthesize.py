"""
认知综合与冲突裁决。
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime
from typing import Any

from src.owner_bootstrap.ingest import (
    archive_candidates,
    load_artifacts,
    load_atomic_units,
    load_clusters,
    take_candidates,
)
from src.owner_bootstrap.llm_utils import USE_LLM, call_text_llm
from src.owner_bootstrap.models import CognitiveProfile, CognitiveRule, EvidenceItem, ImportArtifact, ImportJob

_DIMENSION_TO_FIELD = {
    "value_hierarchy": "value_hierarchy",
    "reasoning_patterns": "reasoning_patterns",
    "decision_policies": "decision_policies",
    "style_surface": "style_surface",
    "knowledge_domains": "knowledge_domains",
    "repeatable_playbooks": "repeatable_playbooks",
    "anti_patterns": "anti_patterns",
}


def _artifact_map(artifacts: list[ImportArtifact]) -> dict[str, ImportArtifact]:
    return {item.artifact_id: item for item in artifacts}


def _unit_map(job: ImportJob) -> dict[str, Any]:
    return {item.unit_id: item for item in load_atomic_units(job)}


def _recency_score(artifact: ImportArtifact) -> float:
    try:
        dt = datetime.fromisoformat(artifact.created_at)
        age_days = max((datetime.now() - dt).days, 0)
    except Exception:
        age_days = 0
    return round(max(0.2, 1.0 - age_days * 0.02), 4)


def _evidence_from_units(units, artifacts) -> list[EvidenceItem]:
    evidence: list[EvidenceItem] = []
    for unit in sorted(units, key=lambda item: item.confidence, reverse=True)[:6]:
        artifact = artifacts.get(unit.artifact_id)
        if not artifact:
            continue
        evidence.append(
            EvidenceItem(
                source_type=artifact.source_type,
                source_id=artifact.artifact_id,
                snippet=unit.text,
                dimension=unit.dimension,
                confidence=unit.confidence,
                recency_score=_recency_score(artifact),
                privacy=artifact.privacy,
                metadata={"label": artifact.label, "path": artifact.path},
            )
        )
    return evidence


async def _resolved_text(declared: list[str], observed: list[str]) -> tuple[str, dict[str, str]]:
    """冲突裁决：LLM 智能合并 declared 和 observed，失败回退取 declared[0]。"""
    if declared and observed:
        merged = await call_text_llm(
            "你是认知裁决器。下面有主用户的自述认知和实际行为观察，可能存在矛盾。"
            "请合并为一条简洁的认知规则（一句话），保留自述意图但标注行为偏差。只输出规则文本。",
            f"自述: {declared[0]}\n行为观察: {observed[0]}",
            max_tokens=200,
            temperature=0.2,
        )
        if merged:
            return merged, {"conflict_note": f"自述: {declared[0]} | 行为: {observed[0]}", "resolved_by": "llm"}
        return declared[0], {"conflict_note": f"自述: {declared[0]} | 行为: {observed[0]}"}
    if declared:
        return declared[0], {}
    if observed:
        return observed[0], {}
    return "", {}


def _priority_for_dimension(dimension: str) -> float:
    if dimension in {"value_hierarchy", "reasoning_patterns", "decision_policies"}:
        return 0.9
    if dimension in {"knowledge_domains", "repeatable_playbooks"}:
        return 0.75
    if dimension == "style_surface":
        return 0.6
    return 0.5


async def _build_rule(cluster, units, artifacts, *, bootstrap_only: bool) -> tuple[CognitiveRule, bool]:
    cluster_units = [units[unit_id] for unit_id in cluster.member_ids if unit_id in units]
    declared = []
    observed = []
    for item in sorted(cluster_units, key=lambda unit: unit.confidence, reverse=True):
        if item.stance == "declared_self" and item.text not in declared:
            declared.append(item.text)
        elif item.stance == "observed_pattern" and item.text not in observed:
            observed.append(item.text)

    resolved_rule, extra = await _resolved_text(declared, observed)
    evidence = _evidence_from_units(cluster_units, artifacts)
    avg_conf = round(sum(item.confidence for item in cluster_units) / max(len(cluster_units), 1), 4)

    # LLM 润色：将 cluster 多条证据综合为一条精炼的认知规则
    if USE_LLM and resolved_rule and len(cluster_units) >= 2:
        evidence_snippets = "\n".join(u.text[:100] for u in cluster_units[:4])
        polished = await call_text_llm(
            "你是认知建模专家。将下面的认知规则和支撑证据综合为一条精炼的主用户认知规则。"
            "要求：一句话概括核心认知，保留具体判断标准，不要空泛。只输出规则文本。",
            f"当前规则: {resolved_rule}\n证据:\n{evidence_snippets}",
            max_tokens=150,
            temperature=0.2,
        )
        if polished:
            extra["original_rule"] = resolved_rule
            extra["polished_by"] = "llm"
            resolved_rule = polished

    rule = CognitiveRule(
        rule_id=f"rule_{uuid.uuid4().hex[:10]}",
        dimension=cluster.dimension,
        summary=cluster.summary,
        declared_self=declared[:3],
        observed_pattern=observed[:3],
        resolved_rule=resolved_rule or cluster.summary,
        confidence=avg_conf,
        priority=_priority_for_dimension(cluster.dimension),
        evidence=evidence,
        metadata={
            "cluster_id": cluster.cluster_id,
            "member_count": len(cluster.member_ids),
            "conflict": cluster.conflict,
            **extra,
        },
    )

    min_evidence = 2 if bootstrap_only else 1
    is_stable = bool(
        resolved_rule
        and len(evidence) >= min_evidence
        and (avg_conf >= 0.5 or any(e.source_type == "correction" for e in evidence))
    )
    return rule, is_stable


def merge_corrections_into_profile(profile: CognitiveProfile, corrections: list[CognitiveRule]) -> CognitiveProfile:
    for rule in corrections:
        field_name = _DIMENSION_TO_FIELD.get(rule.dimension)
        if not field_name:
            profile.uncertainties.insert(0, rule)
            continue
        target = getattr(profile, field_name)
        target.insert(0, rule)
    return profile


# --------------- 候选消费 ---------------

_MAX_CANDIDATES_PER_DIMENSION = 5


def _classify_candidate_dimension(candidate: dict[str, Any]) -> str:
    """将候选记录分类到认知维度（镜像 atomize._detect_dimension 的逻辑）。"""
    content = (candidate.get("content", "") + " " + candidate.get("section", "")).lower()
    if any(kw in content for kw in ("语气", "表达", "措辞", "先说结论")):
        return "style_surface"
    if any(kw in content for kw in ("逻辑", "前提", "推理", "拆")):
        return "reasoning_patterns"
    if any(kw in content for kw in ("止损", "升级", "判断", "决策", "拒绝")):
        return "decision_policies"
    if any(kw in content for kw in ("原则", "底线", "必须", "优先")):
        return "value_hierarchy"
    if any(kw in content for kw in ("擅长", "领域", "知识", "技能", "方法论")):
        return "knowledge_domains"
    if any(kw in content for kw in ("步骤", "流程", "第一步")):
        return "repeatable_playbooks"
    if any(kw in content for kw in ("避免", "不要", "不像我")):
        return "anti_patterns"
    return "reasoning_patterns"


def _candidates_to_rules(candidates: list[dict[str, Any]]) -> list[CognitiveRule]:
    """将候选记录转为低优先级认知规则（置信度 0.72，优先级 0.5）。"""
    rules: list[CognitiveRule] = []
    seen_content: set[str] = set()
    for candidate in candidates:
        content = (candidate.get("content", "") or "").strip()
        if not content or content in seen_content:
            continue
        seen_content.add(content)
        dimension = _classify_candidate_dimension(candidate)
        rules.append(CognitiveRule(
            rule_id=f"candidate_{uuid.uuid4().hex[:10]}",
            dimension=dimension,
            summary=content[:80],
            declared_self=[],
            observed_pattern=[content],
            resolved_rule=content,
            confidence=0.72,
            priority=0.5,
            evidence=[EvidenceItem(
                source_type=candidate.get("source", "candidate"),
                source_id="candidate",
                snippet=content[:200],
                dimension=dimension,
                confidence=0.72,
                recency_score=0.8,
                privacy="private",
            )],
            metadata={
                "from_candidate": True,
                "original_source": candidate.get("source", ""),
                "original_section": candidate.get("section", ""),
            },
        ))
    return rules


async def synthesize_profile(job: ImportJob) -> CognitiveProfile:
    artifacts = _artifact_map(load_artifacts(job))
    units = _unit_map(job)
    clusters = load_clusters(job)
    profile = CognitiveProfile(metadata={"job_id": job.job_id, "bootstrap_only": job.bootstrap_only})

    identity_rules: list[CognitiveRule] = []
    uncertainty_rules: list[CognitiveRule] = []
    section_rules: dict[str, list[CognitiveRule]] = defaultdict(list)

    for cluster in clusters:
        rule, is_stable = await _build_rule(cluster, units, artifacts, bootstrap_only=job.bootstrap_only)
        if cluster.dimension == "identity":
            if is_stable:
                identity_rules.append(rule)
            else:
                uncertainty_rules.append(rule)
            continue

        field_name = _DIMENSION_TO_FIELD.get(cluster.dimension)
        if not field_name:
            uncertainty_rules.append(rule)
            continue

        if is_stable:
            section_rules[field_name].append(rule)
        else:
            uncertainty_rules.append(rule)

    # --- 合并待消费的候选认知更新（来自 evolve/reflect/procedural 的低优先级线索）---
    candidates = take_candidates()
    if candidates:
        candidate_rules = _candidates_to_rules(candidates)
        candidate_counts: dict[str, int] = defaultdict(int)
        for rule in candidate_rules:
            field_name = _DIMENSION_TO_FIELD.get(rule.dimension)
            if field_name and candidate_counts[field_name] < _MAX_CANDIDATES_PER_DIMENSION:
                section_rules[field_name].append(rule)
                candidate_counts[field_name] += 1
            elif not field_name:
                uncertainty_rules.append(rule)
        archive_candidates(candidates)

    if identity_rules:
        primary = identity_rules[0]
        profile.identity = {
            "summary": primary.resolved_rule,
            "confidence": primary.confidence,
            "declared_self": primary.declared_self,
            "observed_pattern": primary.observed_pattern,
            "evidence": [item.to_dict() for item in primary.evidence],
        }

    for field_name in _DIMENSION_TO_FIELD.values():
        rules = sorted(
            section_rules.get(field_name, []),
            key=lambda item: (item.priority, item.confidence, len(item.evidence)),
            reverse=True,
        )[:10]
        setattr(profile, field_name, rules)

    profile.uncertainties = sorted(
        uncertainty_rules,
        key=lambda item: (item.confidence, len(item.evidence)),
        reverse=True,
    )[:20]
    return profile
