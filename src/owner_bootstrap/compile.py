"""
主用户认知底座编译与稳定产物管理。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from src.owner_bootstrap.ingest import (
    BOOTSTRAP_DIR,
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


def compile_owner_public(profile: CognitiveProfile) -> str:
    parts = [
        "# 主用户通用方法论",
        "",
        "> 面向所有用户的脱敏方法论摘要。仅保留可泛化的思维方式、决策规则和能力经验。",
        "",
        _format_rules("通用价值排序", profile.value_hierarchy[:6]),
        "",
        _format_rules("通用推理模式", profile.reasoning_patterns[:6]),
        "",
        _format_rules("通用决策策略", profile.decision_policies[:6]),
        "",
        _format_rules("通用知识能力", profile.knowledge_domains[:6]),
        "",
        _format_rules("可复用流程", profile.repeatable_playbooks[:6]),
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
    safe_append_jsonl(BOOTSTRAP_DIR / "candidates.jsonl", record)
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
