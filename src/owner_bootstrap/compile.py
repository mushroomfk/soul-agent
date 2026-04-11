"""
主用户认知底座编译与稳定产物管理。
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from src.owner_bootstrap.ingest import (
    CANDIDATES_FILE,
    CORRECTIONS_FILE,
    LATEST_EVIDENCE_DB_PATH,
    LATEST_PROFILE_PATH,
    LATEST_SCORECARD_PATH,
    OWNER_PUBLIC_PATH,
    OWNER_SEED_PATH,
    load_state,
    save_state,
    snapshot_current_outputs,
)
from src.owner_bootstrap.models import CognitiveProfile, CognitiveRule, ImportJob
from src.owner_bootstrap.reinforcement import (
    materialize_owner_capabilities,
    record_learning_signal,
)
from src.utils.frontmatter import inject_frontmatter
from src.utils.safe_io import safe_append_jsonl, safe_write_json, safe_write_text


def load_latest_profile() -> CognitiveProfile | None:
    if not LATEST_PROFILE_PATH.exists():
        return None
    try:
        return CognitiveProfile.from_dict(json.loads(LATEST_PROFILE_PATH.read_text(encoding="utf-8")))
    except Exception:
        return None


def is_owner_bootstrap_active() -> bool:
    profile = load_latest_profile()
    return bool(profile and profile.stable_rule_count() > 0)


def _format_rules(title: str, rules: list[CognitiveRule], *, include_conflict: bool = False) -> str:
    if not rules:
        return f"## {title}\n\n（暂无）"
    lines = [f"## {title}", ""]
    for rule in rules:
        lines.append(f"- {rule.resolved_rule}")
        if include_conflict and rule.metadata.get("conflict_note"):
            lines.append(f"  参考冲突: {rule.metadata['conflict_note']}")
    return "\n".join(lines)


def compile_owner_seed(profile: CognitiveProfile) -> str:
    parts = [
        "# 主用户认知底座",
        "",
        "> 这是主用户的高优先级认知底座。优先学习这里的价值排序、判断逻辑与推理路径。",
    ]
    if profile.identity.get("summary"):
        parts.extend(["", "## 身份概览", "", f"- {profile.identity['summary']}"])
    parts.extend(
        [
            "",
            _format_rules("核心价值排序", profile.value_hierarchy),
            "",
            _format_rules("推理模式", profile.reasoning_patterns, include_conflict=True),
            "",
            _format_rules("决策策略", profile.decision_policies, include_conflict=True),
            "",
            _format_rules("表达表层", profile.style_surface),
            "",
            _format_rules("知识与擅长", profile.knowledge_domains),
            "",
            _format_rules("可复用流程", profile.repeatable_playbooks),
            "",
            _format_rules("反模式", profile.anti_patterns),
        ]
    )
    if profile.uncertainties:
        parts.extend(["", _format_rules("暂不确定", profile.uncertainties[:8])])
    return inject_frontmatter(
        "\n".join(parts).strip() + "\n",
        doc_type="owner_seed",
        generator="owner_bootstrap",
    )


# --------------- 公开层脱敏工具 ---------------

_PRIVATE_FACT_MARKERS = re.compile(
    r"我在[^\s]{2,8}做了|我的[^\s]{2,6}公司|"
    r"复购率|营收|收入|客单价|GMV|利润|"
    r"我们公司|我公司|我老板|我同事|"
    r"[一二三四五六七八九十\d]+万|[一二三四五六七八九十\d]+亿|"
    r"我在[^\s]{2,6}[市省区县]"
)

_FIRST_PERSON_REPLACEMENTS = [
    (re.compile(r"我们公司"), "团队"),
    (re.compile(r"我公司"), "团队"),
    (re.compile(r"我的"), "主用户的"),
    (re.compile(r"我会"), "应当"),
    (re.compile(r"我一般"), "通常"),
    (re.compile(r"我(?=[觉更偏喜])"), "主用户"),
]


def _is_private_rule(rule: CognitiveRule) -> bool:
    """判断规则是否包含不应出现在公开输出中的私人内容。"""
    if rule.has_private_evidence:
        return True
    if _PRIVATE_FACT_MARKERS.search(rule.resolved_rule):
        return True
    return False


def _desensitize_rule_text(text: str) -> str:
    """将规则文本中的第一人称私人表达替换为通用表述。"""
    result = text
    for pattern, replacement in _FIRST_PERSON_REPLACEMENTS:
        result = pattern.sub(replacement, result)
    return result


def _public_rules(rules: list[CognitiveRule], limit: int = 6) -> list[CognitiveRule]:
    """过滤私人规则并脱敏文本，用于公开层输出。"""
    filtered: list[CognitiveRule] = []
    for rule in rules:
        if _is_private_rule(rule):
            continue
        public_rule = CognitiveRule(
            rule_id=rule.rule_id,
            dimension=rule.dimension,
            summary=_desensitize_rule_text(rule.summary),
            declared_self=[],
            observed_pattern=[],
            resolved_rule=_desensitize_rule_text(rule.resolved_rule),
            confidence=rule.confidence,
            priority=rule.priority,
            evidence=[],
            metadata={},
        )
        filtered.append(public_rule)
        if len(filtered) >= limit:
            break
    return filtered


def compile_owner_public(profile: CognitiveProfile) -> str:
    """编译面向客户的脱敏方法论，包含内容级过滤和第一人称替换。"""
    parts = [
        "# 主用户通用方法论",
        "",
        "> 面向所有用户的脱敏方法论摘要。仅保留可泛化的思维方式、决策规则和能力经验。",
        "",
        _format_rules("通用价值排序", _public_rules(profile.value_hierarchy, 6)),
        "",
        _format_rules("通用推理模式", _public_rules(profile.reasoning_patterns, 6)),
        "",
        _format_rules("通用决策策略", _public_rules(profile.decision_policies, 6)),
        "",
        _format_rules("通用知识能力", _public_rules(profile.knowledge_domains, 6)),
        "",
        _format_rules("可复用流程", _public_rules(profile.repeatable_playbooks, 6)),
    ]
    return inject_frontmatter(
        "\n".join(parts).strip() + "\n",
        doc_type="owner_public",
        generator="owner_bootstrap",
    )


def write_compiled_outputs(profile: CognitiveProfile, output_dir: str | Path) -> tuple[Path, Path]:
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    seed_path = out_dir / "owner_seed.md"
    public_path = out_dir / "owner_public.md"
    safe_write_text(seed_path, compile_owner_seed(profile))
    safe_write_text(public_path, compile_owner_public(profile))
    return seed_path, public_path


def apply_built_job(job: ImportJob) -> dict[str, Any]:
    if not job.draft_profile_path or not Path(job.draft_profile_path).exists():
        raise RuntimeError("当前任务还没有可应用的 draft_profile.json")
    if not job.scorecard_path or not Path(job.scorecard_path).exists():
        raise RuntimeError("当前任务还没有可应用的 scorecard.json")

    scorecard = json.loads(Path(job.scorecard_path).read_text(encoding="utf-8"))
    if not scorecard.get("allow_apply"):
        raise RuntimeError("评分未达标，暂不允许 apply")

    profile = CognitiveProfile.from_dict(json.loads(Path(job.draft_profile_path).read_text(encoding="utf-8")))
    snapshot_dir = snapshot_current_outputs()
    seed_path, public_path = write_compiled_outputs(profile, Path(job.output_dir))

    safe_write_json(LATEST_PROFILE_PATH, profile.to_dict())
    safe_write_json(LATEST_SCORECARD_PATH, scorecard)
    shutil.copy2(seed_path, OWNER_SEED_PATH)
    shutil.copy2(public_path, OWNER_PUBLIC_PATH)
    capability_outputs = materialize_owner_capabilities(profile)

    evidence_path = Path(job.evidence_db_path)
    if evidence_path.exists():
        LATEST_EVIDENCE_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(evidence_path, LATEST_EVIDENCE_DB_PATH)

    state = load_state()
    state.update(
        {
            "current_job_id": job.job_id,
            "applied_at": job.updated_at,
            "snapshot_dir": str(snapshot_dir),
            "seed_path": str(OWNER_SEED_PATH),
            "public_path": str(OWNER_PUBLIC_PATH),
        }
    )
    save_state(state)
    return {
        "snapshot_dir": str(snapshot_dir),
        "owner_seed_path": str(OWNER_SEED_PATH),
        "owner_public_path": str(OWNER_PUBLIC_PATH),
        "latest_profile_path": str(LATEST_PROFILE_PATH),
        **capability_outputs,
    }


def record_candidate_cognitive_update(
    source: str,
    section: str,
    content: str,
    *,
    metadata: dict[str, Any] | None = None,
) -> None:
    record = {
        "source": source,
        "section": section,
        "content": content,
        "metadata": metadata or {},
    }
    safe_append_jsonl(CANDIDATES_FILE, record)
    record_learning_signal(
        "candidate_update",
        section,
        content,
        metadata={"source": source, **(metadata or {})},
    )


def record_correction(text: str, *, sender_id: str) -> None:
    safe_append_jsonl(
        CORRECTIONS_FILE,
        {
            "text": text,
            "sender_id": sender_id,
        },
    )
    record_learning_signal(
        "correction",
        "correction",
        text,
        metadata={"sender_id": sender_id},
    )
