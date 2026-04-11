"""
认知综合与冲突裁决。
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime
from typing import Any

from src.owner_bootstrap.ingest import load_artifacts, load_atomic_units, load_clusters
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


def _resolved_text(declared: list[str], observed: list[str]) -> tuple[str, dict[str, str]]:
    if declared and observed:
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


def _build_rule(cluster, units, artifacts, *, bootstrap_only: bool) -> tuple[CognitiveRule, bool]:
    cluster_units = [units[unit_id] for unit_id in cluster.member_ids if unit_id in units]
    declared = []
    observed = []
    for item in sorted(cluster_units, key=lambda unit: unit.confidence, reverse=True):
        if item.stance == "declared_self" and item.text not in declared:
            declared.append(item.text)
        elif item.stance == "observed_pattern" and item.text not in observed:
            observed.append(item.text)

    resolved_rule, extra = _resolved_text(declared, observed)
    evidence = _evidence_from_units(cluster_units, artifacts)
    avg_conf = round(sum(item.confidence for item in cluster_units) / max(len(cluster_units), 1), 4)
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


def synthesize_profile(job: ImportJob) -> CognitiveProfile:
    artifacts = _artifact_map(load_artifacts(job))
    units = _unit_map(job)
    clusters = load_clusters(job)
    profile = CognitiveProfile(metadata={"job_id": job.job_id, "bootstrap_only": job.bootstrap_only})

    identity_rules: list[CognitiveRule] = []
    uncertainty_rules: list[CognitiveRule] = []
    section_rules: dict[str, list[CognitiveRule]] = defaultdict(list)

    for cluster in clusters:
        rule, is_stable = _build_rule(cluster, units, artifacts, bootstrap_only=job.bootstrap_only)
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
