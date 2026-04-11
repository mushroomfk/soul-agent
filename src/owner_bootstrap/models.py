"""
主用户认知蒸馏数据模型。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class EvidenceItem:
    source_type: str
    source_id: str
    snippet: str
    dimension: str
    confidence: float
    recency_score: float
    privacy: str = "private"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EvidenceItem":
        return cls(
            source_type=str(data.get("source_type", "")),
            source_id=str(data.get("source_id", "")),
            snippet=str(data.get("snippet", "")),
            dimension=str(data.get("dimension", "")),
            confidence=float(data.get("confidence", 0.0) or 0.0),
            recency_score=float(data.get("recency_score", 0.0) or 0.0),
            privacy=str(data.get("privacy", "private") or "private"),
            metadata=dict(data.get("metadata", {}) or {}),
        )


@dataclass
class ImportArtifact:
    artifact_id: str
    source_type: str
    label: str
    text: str = ""
    path: str = ""
    media_type: str = "text"
    privacy: str = "private"
    created_at: str = field(default_factory=_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ImportArtifact":
        return cls(
            artifact_id=str(data.get("artifact_id", "")),
            source_type=str(data.get("source_type", "text")),
            label=str(data.get("label", "")),
            text=str(data.get("text", "")),
            path=str(data.get("path", "")),
            media_type=str(data.get("media_type", "text")),
            privacy=str(data.get("privacy", "private")),
            created_at=str(data.get("created_at", _now_iso())),
            metadata=dict(data.get("metadata", {}) or {}),
        )


@dataclass
class AtomicUnit:
    unit_id: str
    artifact_id: str
    source_type: str
    dimension: str
    text: str
    stance: str
    confidence: float
    created_at: str = field(default_factory=_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AtomicUnit":
        return cls(
            unit_id=str(data.get("unit_id", "")),
            artifact_id=str(data.get("artifact_id", "")),
            source_type=str(data.get("source_type", "")),
            dimension=str(data.get("dimension", "")),
            text=str(data.get("text", "")),
            stance=str(data.get("stance", "observed_pattern")),
            confidence=float(data.get("confidence", 0.0) or 0.0),
            created_at=str(data.get("created_at", _now_iso())),
            metadata=dict(data.get("metadata", {}) or {}),
        )


@dataclass
class ClusteredUnit:
    cluster_id: str
    dimension: str
    summary: str
    member_ids: list[str] = field(default_factory=list)
    confidence: float = 0.0
    conflict: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ClusteredUnit":
        return cls(
            cluster_id=str(data.get("cluster_id", "")),
            dimension=str(data.get("dimension", "")),
            summary=str(data.get("summary", "")),
            member_ids=list(data.get("member_ids", []) or []),
            confidence=float(data.get("confidence", 0.0) or 0.0),
            conflict=bool(data.get("conflict", False)),
            metadata=dict(data.get("metadata", {}) or {}),
        )


@dataclass
class CognitiveRule:
    rule_id: str
    dimension: str
    summary: str
    declared_self: list[str] = field(default_factory=list)
    observed_pattern: list[str] = field(default_factory=list)
    resolved_rule: str = ""
    confidence: float = 0.0
    priority: float = 0.5
    evidence: list[EvidenceItem] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def has_private_evidence(self) -> bool:
        """所有证据均为 private 时返回 True — 该规则完全来源于私人素材。"""
        if not self.evidence:
            return False
        return all(e.privacy == "private" for e in self.evidence)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["evidence"] = [item.to_dict() for item in self.evidence]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CognitiveRule":
        return cls(
            rule_id=str(data.get("rule_id", "")),
            dimension=str(data.get("dimension", "")),
            summary=str(data.get("summary", "")),
            declared_self=list(data.get("declared_self", []) or []),
            observed_pattern=list(data.get("observed_pattern", []) or []),
            resolved_rule=str(data.get("resolved_rule", "")),
            confidence=float(data.get("confidence", 0.0) or 0.0),
            priority=float(data.get("priority", 0.5) or 0.5),
            evidence=[
                EvidenceItem.from_dict(item)
                for item in list(data.get("evidence", []) or [])
                if isinstance(item, dict)
            ],
            metadata=dict(data.get("metadata", {}) or {}),
        )


@dataclass
class CognitiveProfile:
    identity: dict[str, Any] = field(default_factory=dict)
    value_hierarchy: list[CognitiveRule] = field(default_factory=list)
    reasoning_patterns: list[CognitiveRule] = field(default_factory=list)
    decision_policies: list[CognitiveRule] = field(default_factory=list)
    style_surface: list[CognitiveRule] = field(default_factory=list)
    knowledge_domains: list[CognitiveRule] = field(default_factory=list)
    repeatable_playbooks: list[CognitiveRule] = field(default_factory=list)
    anti_patterns: list[CognitiveRule] = field(default_factory=list)
    uncertainties: list[CognitiveRule] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "identity": self.identity,
            "value_hierarchy": [item.to_dict() for item in self.value_hierarchy],
            "reasoning_patterns": [item.to_dict() for item in self.reasoning_patterns],
            "decision_policies": [item.to_dict() for item in self.decision_policies],
            "style_surface": [item.to_dict() for item in self.style_surface],
            "knowledge_domains": [item.to_dict() for item in self.knowledge_domains],
            "repeatable_playbooks": [item.to_dict() for item in self.repeatable_playbooks],
            "anti_patterns": [item.to_dict() for item in self.anti_patterns],
            "uncertainties": [item.to_dict() for item in self.uncertainties],
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CognitiveProfile":
        def _rules(key: str) -> list[CognitiveRule]:
            return [
                CognitiveRule.from_dict(item)
                for item in list(data.get(key, []) or [])
                if isinstance(item, dict)
            ]

        return cls(
            identity=dict(data.get("identity", {}) or {}),
            value_hierarchy=_rules("value_hierarchy"),
            reasoning_patterns=_rules("reasoning_patterns"),
            decision_policies=_rules("decision_policies"),
            style_surface=_rules("style_surface"),
            knowledge_domains=_rules("knowledge_domains"),
            repeatable_playbooks=_rules("repeatable_playbooks"),
            anti_patterns=_rules("anti_patterns"),
            uncertainties=_rules("uncertainties"),
            metadata=dict(data.get("metadata", {}) or {}),
        )

    def stable_rule_count(self) -> int:
        return sum(
            len(getattr(self, field_name))
            for field_name in (
                "value_hierarchy",
                "reasoning_patterns",
                "decision_policies",
                "style_surface",
                "knowledge_domains",
                "repeatable_playbooks",
                "anti_patterns",
            )
        )


@dataclass
class ImportJob:
    job_id: str
    owner_sender_id: str
    state: str
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    artifact_count: int = 0
    atomic_count: int = 0
    cluster_count: int = 0
    has_chat_history: bool = False
    bootstrap_only: bool = False
    last_error: str = ""
    draft_profile_path: str = ""
    scorecard_path: str = ""
    evidence_db_path: str = ""
    output_dir: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def touch(self, *, state: str | None = None) -> None:
        if state:
            self.state = state
        self.updated_at = _now_iso()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ImportJob":
        return cls(
            job_id=str(data.get("job_id", "")),
            owner_sender_id=str(data.get("owner_sender_id", "")),
            state=str(data.get("state", "collecting")),
            created_at=str(data.get("created_at", _now_iso())),
            updated_at=str(data.get("updated_at", _now_iso())),
            artifact_count=int(data.get("artifact_count", 0) or 0),
            atomic_count=int(data.get("atomic_count", 0) or 0),
            cluster_count=int(data.get("cluster_count", 0) or 0),
            has_chat_history=bool(data.get("has_chat_history", False)),
            bootstrap_only=bool(data.get("bootstrap_only", False)),
            last_error=str(data.get("last_error", "")),
            draft_profile_path=str(data.get("draft_profile_path", "")),
            scorecard_path=str(data.get("scorecard_path", "")),
            evidence_db_path=str(data.get("evidence_db_path", "")),
            output_dir=str(data.get("output_dir", "")),
            metadata=dict(data.get("metadata", {}) or {}),
        )
