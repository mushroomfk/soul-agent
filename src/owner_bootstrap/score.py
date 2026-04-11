"""
主用户认知蒸馏评分。
"""

from __future__ import annotations

import re
from collections import Counter

from src.owner_bootstrap.ingest import load_artifacts
from src.owner_bootstrap.models import CognitiveProfile, ImportJob

_WEIGHTS = {
    "reasoning_match": 0.30,
    "decision_match": 0.30,
    "value_match": 0.20,
    "style_match": 0.10,
    "fact_consistency": 0.10,
}


def _coverage_score(items) -> float:
    if not items:
        return 0.0
    return round(
        min(
            1.0,
            sum(item.confidence for item in items) / max(len(items), 1),
        ),
        4,
    )


def _validation_artifacts(job: ImportJob):
    artifacts = [item for item in load_artifacts(job) if item.source_type == "chat" and item.text.strip()]
    if not artifacts:
        return []
    start = max(1, len(artifacts) // 5)
    return artifacts[-start:]


def _keyword_hit_rate(items, artifacts) -> float:
    if not items:
        return 0.0
    if not artifacts:
        return _coverage_score(items)
    matched = 0
    total = 0
    for artifact in artifacts:
        text = artifact.text
        for item in items:
            total += 1
            keywords = [
                token
                for token in re.findall(r"[\u4e00-\u9fff]{2,5}|[A-Za-z]{2,}", item.resolved_rule)
                if len(token) >= 2
            ]
            if any(keyword in text for keyword in keywords[:4]):
                matched += 1
    if total == 0:
        return _coverage_score(items)
    return round(matched / total, 4)


def _fact_consistency(profile: CognitiveProfile) -> float:
    conflict_count = sum(
        1
        for section in (
            profile.value_hierarchy,
            profile.reasoning_patterns,
            profile.decision_policies,
            profile.style_surface,
            profile.knowledge_domains,
            profile.repeatable_playbooks,
            profile.anti_patterns,
        )
        for item in section
        if item.metadata.get("conflict")
    )
    uncertainty_penalty = min(len(profile.uncertainties) * 0.03, 0.35)
    conflict_penalty = min(conflict_count * 0.08, 0.4)
    return round(max(0.0, 1.0 - conflict_penalty - uncertainty_penalty), 4)


def _blended_score(items, artifacts) -> float:
    hit = _keyword_hit_rate(items, artifacts)
    coverage = _coverage_score(items)
    if not artifacts:
        return coverage
    if len(artifacts) < 3:
        return round(max(hit, coverage), 4)
    return round(hit * 0.45 + coverage * 0.55, 4)


def build_scorecard(job: ImportJob, profile: CognitiveProfile) -> dict:
    """构建评分卡。bootstrap_only 模式会施加惩罚系数并收紧门槛。"""
    validation = _validation_artifacts(job)
    reasoning_match = _blended_score(profile.reasoning_patterns, validation)
    decision_match = _blended_score(profile.decision_policies, validation)
    value_match = _blended_score(profile.value_hierarchy, validation)
    style_match = _blended_score(profile.style_surface, validation)
    fact_consistency = _fact_consistency(profile)
    total = round(
        reasoning_match * _WEIGHTS["reasoning_match"]
        + decision_match * _WEIGHTS["decision_match"]
        + value_match * _WEIGHTS["value_match"]
        + style_match * _WEIGHTS["style_match"]
        + fact_consistency * _WEIGHTS["fact_consistency"],
        4,
    )

    # bootstrap_only 惩罚：无聊天记录交叉验证时，评分打折 + 门槛提升
    warnings: list[str] = []
    bootstrap_penalty: float = 1.0
    if job.bootstrap_only:
        bootstrap_penalty = 0.88
        total = round(total * bootstrap_penalty, 4)
        warnings.append("无聊天记录交叉验证，评分仅基于覆盖度")

    stable_count = profile.stable_rule_count()

    scorecard = {
        "job_id": job.job_id,
        "bootstrap_only": job.bootstrap_only,
        "artifact_count": job.artifact_count,
        "validation_chat_samples": len(validation),
        "stable_rule_count": stable_count,
        "uncertainty_count": len(profile.uncertainties),
        "bootstrap_penalty": bootstrap_penalty,
        "warnings": warnings,
        "dimension_counts": dict(
            Counter(
                [
                    *["value_hierarchy"] * len(profile.value_hierarchy),
                    *["reasoning_patterns"] * len(profile.reasoning_patterns),
                    *["decision_policies"] * len(profile.decision_policies),
                    *["style_surface"] * len(profile.style_surface),
                    *["knowledge_domains"] * len(profile.knowledge_domains),
                    *["repeatable_playbooks"] * len(profile.repeatable_playbooks),
                    *["anti_patterns"] * len(profile.anti_patterns),
                ]
            )
        ),
        "scores": {
            "reasoning_match": reasoning_match,
            "decision_match": decision_match,
            "value_match": value_match,
            "style_match": style_match,
            "fact_consistency": fact_consistency,
            "total": total,
        },
    }
    # bootstrap_only 模式门槛更严：总分 >= 0.72 且稳定规则 >= 5
    threshold = 0.72 if job.bootstrap_only else 0.62
    scorecard["allow_apply"] = bool(
        total >= threshold
        and reasoning_match >= 0.55
        and decision_match >= 0.55
        and fact_consistency >= 0.5
        and (stable_count >= 5 if job.bootstrap_only else True)
    )
    return scorecard
