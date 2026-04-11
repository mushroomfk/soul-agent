"""
主用户技能沉淀、强化学习记录与专业知识库编译。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from src.config import SKILLS_DIR
from src.memory.wiki_index import rebuild_index
from src.owner_bootstrap.ingest import BOOTSTRAP_DIR, LATEST_PROFILE_PATH
from src.utils.logger import logger
from src.owner_bootstrap.knowledge import build_knowledge_index
from src.owner_bootstrap.models import CognitiveProfile, CognitiveRule
from src.skills.loader import skill_registry
from src.utils.safe_io import safe_append_jsonl, safe_write_json, safe_write_text

KNOWLEDGE_DIR = BOOTSTRAP_DIR / "knowledge"
OWNER_KNOWLEDGE_SUMMARY_PATH = BOOTSTRAP_DIR / "owner_knowledge.md"
SKILL_REINFORCEMENT_PATH = BOOTSTRAP_DIR / "skill_reinforcement.json"
LEARNING_SIGNALS_PATH = BOOTSTRAP_DIR / "learning_signals.jsonl"
LEARNING_JOURNAL_PATH = BOOTSTRAP_DIR / "learning_journal.md"

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,6}|[A-Za-z]{2,}")
_SPLIT_RE = re.compile(r"(?:第一步|第二步|第三步|第四步|第五步|最后|然后|再|接着|->|→)")
_GENERIC_TOKENS = {
    "主用户", "方法", "方式", "能力", "经验", "问题", "信息", "逻辑", "结论", "建议",
    "内容", "流程", "步骤", "知识", "技能", "领域", "框架", "优先", "处理", "需要",
}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _ensure_dirs() -> None:
    BOOTSTRAP_DIR.mkdir(parents=True, exist_ok=True)
    KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except Exception:
            continue
        if isinstance(parsed, dict):
            rows.append(parsed)
    return rows


def _clip(text: str, limit: int = 72) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _keywords(text: str, limit: int = 5) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for token in _TOKEN_RE.findall(text or ""):
        token = token.strip().lower()
        if len(token) < 2 or token in seen or token in _GENERIC_TOKENS:
            continue
        seen.add(token)
        result.append(token)
        if len(result) >= limit:
            break
    return result


def _stable_name(prefix: str, text: str) -> str:
    digest = hashlib.md5(text.encode("utf-8")).hexdigest()[:10]
    return f"owner_{prefix}_{digest}"


def _score_rule_overlap(rule: CognitiveRule, tokens: list[str]) -> int:
    if not tokens:
        return 0
    haystack = " ".join(
        [
            rule.summary,
            rule.resolved_rule,
            *rule.declared_self,
            *rule.observed_pattern,
        ]
    ).lower()
    return sum(1 for token in tokens if token in haystack)


def _matching_rules(rules: list[CognitiveRule], tokens: list[str], limit: int = 3) -> list[CognitiveRule]:
    ranked = sorted(
        rules,
        key=lambda item: (_score_rule_overlap(item, tokens), item.confidence, item.priority),
        reverse=True,
    )
    if tokens:
        ranked = [item for item in ranked if _score_rule_overlap(item, tokens) > 0] or ranked
    return ranked[:limit]


def _infer_steps(rule: CognitiveRule) -> list[str]:
    raw = re.sub(r"^[\-\d\.\s]+", "", rule.resolved_rule).strip()
    if not raw:
        return []

    segments = [item.strip(" ，。；;") for item in _SPLIT_RE.split(raw) if item.strip(" ，。；;")]
    deduped: list[str] = []
    seen: set[str] = set()
    for segment in segments:
        if len(segment) < 4:
            continue
        normalized = re.sub(r"\s+", " ", segment)
        if normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped[:5]


def _format_rule_lines(rules: list[CognitiveRule], limit: int = 3) -> list[str]:
    return [f"- {item.resolved_rule}" for item in rules[:limit] if item.resolved_rule]


def _knowledge_refs_for_rule(rule: CognitiveRule, profile: CognitiveProfile, limit: int = 3) -> list[CognitiveRule]:
    tokens = _keywords(rule.resolved_rule, limit=6)
    return _matching_rules(profile.knowledge_domains, tokens, limit=limit)


def _build_skill_content(
    label: str,
    rule: CognitiveRule,
    profile: CognitiveProfile,
    *,
    domain_seed: bool,
) -> tuple[str, list[str]]:
    tokens = _keywords(rule.resolved_rule, limit=6)
    knowledge_rules = _knowledge_refs_for_rule(rule, profile, limit=3)
    reasoning_rules = _matching_rules(profile.reasoning_patterns, tokens, limit=3)
    decision_rules = _matching_rules(profile.decision_policies, tokens, limit=3)
    value_rules = _matching_rules(profile.value_hierarchy, tokens, limit=2)
    anti_rules = _matching_rules(profile.anti_patterns, tokens, limit=2)
    style_rules = _matching_rules(profile.style_surface, tokens, limit=2)
    steps = _infer_steps(rule)

    lines = [
        f"# {label}",
        "",
        "## 任务定义",
        "",
        f"- {rule.resolved_rule}",
        f"- 置信度: {rule.confidence:.2f}",
    ]
    if domain_seed:
        lines.append("- 这是从主用户稳定擅长领域反推出来的技能骨架，后续会靠使用和纠偏继续强化。")

    lines.extend(["", "## 执行步骤", ""])
    if steps:
        for idx, step in enumerate(steps, start=1):
            lines.append(f"{idx}. {step}")
    else:
        lines.extend(
            [
                "1. 先明确目标、约束和风险，再确认前提是否成立。",
                f"2. 围绕“{_clip(rule.resolved_rule, 32)}”组织执行与输出。",
                "3. 交付前做证据校验、冲突排查和止损检查。",
            ]
        )

    if reasoning_rules:
        lines.extend(["", "## 推理路径", ""])
        lines.extend(_format_rule_lines(reasoning_rules))
    if decision_rules:
        lines.extend(["", "## 决策规则", ""])
        lines.extend(_format_rule_lines(decision_rules))
    if value_rules:
        lines.extend(["", "## 价值约束", ""])
        lines.extend(_format_rule_lines(value_rules))
    if style_rules:
        lines.extend(["", "## 表达要求", ""])
        lines.extend(_format_rule_lines(style_rules, limit=2))
    if anti_rules:
        lines.extend(["", "## 不要这样做", ""])
        lines.extend(_format_rule_lines(anti_rules, limit=2))
    if knowledge_rules:
        lines.extend(["", "## 相关知识域", ""])
        for item in knowledge_rules:
            lines.append(f"- {item.resolved_rule}")

    return "\n".join(lines).strip() + "\n", [item.resolved_rule for item in knowledge_rules]


def _skill_spec_from_rule(
    rule: CognitiveRule,
    profile: CognitiveProfile,
    *,
    prefix: str,
    label_prefix: str,
    domain_seed: bool = False,
) -> dict[str, Any]:
    label = f"{label_prefix}{_clip(rule.resolved_rule, 18)}"
    description = _clip(rule.resolved_rule, 42)
    triggers = _keywords(rule.resolved_rule, limit=4) or _keywords(rule.summary, limit=4)
    content, knowledge_refs = _build_skill_content(label, rule, profile, domain_seed=domain_seed)
    return {
        "name": _stable_name(prefix, rule.resolved_rule),
        "label": label,
        "description": description,
        "triggers": triggers,
        "content": content,
        "rule_id": rule.rule_id,
        "confidence": rule.confidence,
        "source_dimension": rule.dimension,
        "knowledge_refs": knowledge_refs,
    }


def _desired_skill_specs(profile: CognitiveProfile) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for rule in profile.repeatable_playbooks[:6]:
        spec = _skill_spec_from_rule(
            rule,
            profile,
            prefix="playbook",
            label_prefix="主用户技能·",
        )
        if spec["name"] not in seen_names:
            specs.append(spec)
            seen_names.add(spec["name"])

    if len(specs) < 3:
        for rule in profile.knowledge_domains[: max(0, 3 - len(specs))]:
            spec = _skill_spec_from_rule(
                rule,
                profile,
                prefix="domain",
                label_prefix="领域技能·",
                domain_seed=True,
            )
            if spec["name"] not in seen_names:
                specs.append(spec)
                seen_names.add(spec["name"])
    return specs[:6]


def _render_skill_file(spec: dict[str, Any]) -> str:
    triggers = spec.get("triggers") or []
    if triggers:
        trigger_block = "\n".join(f"  - {item}" for item in triggers)
    else:
        trigger_block = "  []"
    return (
        "---\n"
        f"name: {spec['name']}\n"
        f"label: {spec['label']}\n"
        f"description: {spec['description']}\n"
        "version: 1\n"
        "triggers:\n"
        f"{trigger_block}\n"
        "tools: []\n"
        "author: owner_bootstrap\n"
        "status: active\n"
        "---\n\n"
        f"{spec['content'].strip()}\n"
    )


def _sync_skill_files(specs: list[dict[str, Any]]) -> None:
    desired_names = {spec["name"] for spec in specs}
    existing_managed = {
        meta.name: meta
        for meta in skill_registry.list_skills()
        if meta.author == "owner_bootstrap"
    }

    for stale_name in set(existing_managed) - desired_names:
        stale_dir = existing_managed[stale_name].path.parent
        if stale_dir.exists():
            shutil.rmtree(stale_dir, ignore_errors=True)

    for spec in specs:
        skill_dir = SKILLS_DIR / spec["name"]
        skill_dir.mkdir(parents=True, exist_ok=True)
        safe_write_text(skill_dir / "SKILL.md", _render_skill_file(spec))

    skill_registry.reload()


def _compute_signal_match(spec: dict[str, Any], signal: dict[str, Any]) -> bool:
    content = str(signal.get("content", "")).lower()
    if not content:
        return False
    tokens = [*spec.get("triggers", []), *spec.get("knowledge_refs", [])]
    tokens.extend(_keywords(spec.get("description", ""), limit=4))
    return any(token.lower() in content for token in tokens if token)


def _mastery_stage(score: float) -> str:
    if score >= 0.82:
        return "mastered"
    if score >= 0.66:
        return "reinforced"
    if score >= 0.48:
        return "practice"
    return "seed"


def _mastery_score(
    *,
    confidence: float,
    usage_count: int,
    candidate_updates: int,
    correction_count: int,
) -> float:
    score = 0.25 + confidence * 0.35
    score += min(0.22, math.log1p(max(usage_count, 0)) * 0.08)
    score += min(0.14, candidate_updates * 0.03)
    score -= min(0.18, correction_count * 0.05)
    return round(max(0.0, min(score, 0.98)), 4)


def _build_reinforcement_state(
    profile: CognitiveProfile,
    specs: list[dict[str, Any]],
) -> dict[str, Any]:
    previous = _read_json(SKILL_REINFORCEMENT_PATH)
    previous_skills = dict(previous.get("skills", {}) or {})
    signals = _read_jsonl(LEARNING_SIGNALS_PATH)

    skills: dict[str, Any] = {}
    for spec in specs:
        prev = dict(previous_skills.get(spec["name"], {}) or {})
        usage_count = int(prev.get("usage_count", 0) or 0)
        last_used_at = str(prev.get("last_used_at", "") or "")
        correction_count = sum(
            1
            for signal in signals
            if signal.get("signal_type") == "correction" and _compute_signal_match(spec, signal)
        )
        candidate_updates = sum(
            1
            for signal in signals
            if signal.get("signal_type") in {"candidate_update", "evolve_signal"} and _compute_signal_match(spec, signal)
        )
        mastery = _mastery_score(
            confidence=float(spec["confidence"]),
            usage_count=usage_count,
            candidate_updates=candidate_updates,
            correction_count=correction_count,
        )
        skills[spec["name"]] = {
            "label": spec["label"],
            "description": spec["description"],
            "confidence": spec["confidence"],
            "source_rule_id": spec["rule_id"],
            "source_dimension": spec["source_dimension"],
            "knowledge_refs": spec["knowledge_refs"],
            "triggers": spec["triggers"],
            "usage_count": usage_count,
            "last_used_at": last_used_at,
            "candidate_updates": candidate_updates,
            "correction_count": correction_count,
            "mastery_score": mastery,
            "stage": _mastery_stage(mastery),
        }

    return {
        "updated_at": _now_iso(),
        "profile_job_id": profile.metadata.get("job_id", ""),
        "skills": skills,
    }


def _knowledge_file_name(rule: CognitiveRule) -> str:
    digest = hashlib.md5(rule.resolved_rule.encode("utf-8")).hexdigest()[:10]
    return f"domain_{digest}.md"


def _build_domain_doc(
    rule: CognitiveRule,
    profile: CognitiveProfile,
    skill_state: dict[str, Any],
) -> str:
    tokens = _keywords(rule.resolved_rule, limit=6)
    related_reasoning = _matching_rules(profile.reasoning_patterns, tokens, limit=3)
    related_decisions = _matching_rules(profile.decision_policies, tokens, limit=3)
    related_values = _matching_rules(profile.value_hierarchy, tokens, limit=2)
    related_playbooks = _matching_rules(profile.repeatable_playbooks, tokens, limit=3)
    related_skills = [
        item for item in skill_state.values()
        if any(token in " ".join(item.get("knowledge_refs", [])).lower() for token in tokens)
    ][:3]

    lines = [
        f"# {_clip(rule.resolved_rule, 32)}",
        "",
        "## 领域定义",
        "",
        f"- {rule.resolved_rule}",
        f"- 置信度: {rule.confidence:.2f}",
    ]
    if related_reasoning:
        lines.extend(["", "## 主用户推理路径", ""])
        lines.extend(_format_rule_lines(related_reasoning))
    if related_decisions:
        lines.extend(["", "## 决策准则", ""])
        lines.extend(_format_rule_lines(related_decisions))
    if related_values:
        lines.extend(["", "## 价值边界", ""])
        lines.extend(_format_rule_lines(related_values))
    if related_playbooks:
        lines.extend(["", "## 可复用流程", ""])
        lines.extend(_format_rule_lines(related_playbooks))
    if related_skills:
        lines.extend(["", "## 已沉淀技能", ""])
        for item in related_skills:
            lines.append(
                f"- {item['label']} (`{item['stage']}`, mastery={item['mastery_score']:.2f})"
            )
    return "\n".join(lines).strip() + "\n"


def _write_knowledge_docs(profile: CognitiveProfile, reinforcement_state: dict[str, Any]) -> list[Path]:
    for file in KNOWLEDGE_DIR.glob("*.md"):
        file.unlink()

    paths: list[Path] = []
    for rule in profile.knowledge_domains[:8]:
        target = KNOWLEDGE_DIR / _knowledge_file_name(rule)
        safe_write_text(target, _build_domain_doc(rule, profile, reinforcement_state.get("skills", {})))
        paths.append(target)
    return paths


def _render_knowledge_summary(
    profile: CognitiveProfile,
    reinforcement_state: dict[str, Any],
    knowledge_paths: list[Path],
) -> str:
    skills = sorted(
        reinforcement_state.get("skills", {}).values(),
        key=lambda item: (item.get("mastery_score", 0.0), item.get("usage_count", 0)),
        reverse=True,
    )
    lines = [
        "# 主用户专业知识库摘要",
        "",
        "> 这是主用户在长期蒸馏、技能沉淀与强化学习后得到的专业能力摘要。",
        "",
        "## 核心知识域",
        "",
    ]
    for rule, path in zip(profile.knowledge_domains[:8], knowledge_paths, strict=False):
        lines.append(f"- {rule.resolved_rule} -> {path.name}")

    lines.extend(["", "## 强化中的技能", ""])
    if skills:
        for item in skills[:6]:
            lines.append(
                f"- {item['label']} | stage={item['stage']} | mastery={item['mastery_score']:.2f} | usage={item['usage_count']}"
            )
    else:
        lines.append("- 暂无")

    lines.extend(["", "## 持续学习机制", ""])
    lines.extend(
        [
            "- 技能在每次被调用后累计 usage_count，并更新 mastery 分数。",
            "- evolve/reflect/procedural 产出的候选认知改动会作为学习信号沉淀。",
            "- owner-correct 会直接增加纠偏权重，防止错误模式被继续强化。",
        ]
    )
    return "\n".join(lines).strip() + "\n"


def _render_learning_journal(reinforcement_state: dict[str, Any]) -> str:
    skills = sorted(
        reinforcement_state.get("skills", {}).items(),
        key=lambda item: (item[1].get("mastery_score", 0.0), item[1].get("usage_count", 0)),
        reverse=True,
    )
    lines = [
        "# 主用户技能强化日志",
        "",
        f"> 更新于 {reinforcement_state.get('updated_at', _now_iso())}",
        "",
    ]
    if not skills:
        lines.append("- 暂无技能强化记录")
        return "\n".join(lines) + "\n"

    for name, item in skills[:10]:
        lines.extend(
            [
                f"## {item['label']} ({name})",
                "",
                f"- stage: {item['stage']}",
                f"- mastery: {item['mastery_score']:.2f}",
                f"- usage_count: {item['usage_count']}",
                f"- candidate_updates: {item['candidate_updates']}",
                f"- correction_count: {item['correction_count']}",
                "",
            ]
        )
    return "\n".join(lines).strip() + "\n"


def _load_latest_profile() -> CognitiveProfile | None:
    raw = _read_json(LATEST_PROFILE_PATH)
    if not raw:
        return None
    try:
        return CognitiveProfile.from_dict(raw)
    except Exception:
        return None


def materialize_owner_capabilities(profile: CognitiveProfile) -> dict[str, Any]:
    _ensure_dirs()

    specs = _desired_skill_specs(profile)
    _sync_skill_files(specs)

    reinforcement_state = _build_reinforcement_state(profile, specs)
    safe_write_json(SKILL_REINFORCEMENT_PATH, reinforcement_state)

    knowledge_paths = _write_knowledge_docs(profile, reinforcement_state)
    safe_write_text(
        OWNER_KNOWLEDGE_SUMMARY_PATH,
        _render_knowledge_summary(profile, reinforcement_state, knowledge_paths),
    )
    safe_write_text(LEARNING_JOURNAL_PATH, _render_learning_journal(reinforcement_state))
    knowledge_index_outputs = build_knowledge_index(profile, reinforcement_state)

    try:
        rebuild_index()
    except Exception as e:
        logger.warning(f"wiki 索引重建失败: {e}")

    return {
        "skill_count": len(specs),
        "knowledge_doc_count": len(knowledge_paths),
        "reinforcement_path": str(SKILL_REINFORCEMENT_PATH),
        "knowledge_summary_path": str(OWNER_KNOWLEDGE_SUMMARY_PATH),
        **knowledge_index_outputs,
    }


def record_learning_signal(
    signal_type: str,
    section: str,
    content: str,
    *,
    metadata: dict[str, Any] | None = None,
) -> None:
    _ensure_dirs()
    safe_append_jsonl(
        LEARNING_SIGNALS_PATH,
        {
            "timestamp": _now_iso(),
            "signal_type": signal_type,
            "section": section,
            "content": content,
            "metadata": metadata or {},
        },
    )


def record_skill_activation(skill_name: str, *, sender_id: str) -> None:
    """记录技能激活，使用文件锁保证并发安全的 read-modify-write。"""
    from src.utils.safe_io import safe_read_modify_write_json

    _found = False

    def _update(state: dict[str, Any]) -> dict[str, Any]:
        nonlocal _found
        skills = dict(state.get("skills", {}) or {})
        if skill_name not in skills:
            return state
        _found = True
        entry = dict(skills[skill_name])
        entry["usage_count"] = int(entry.get("usage_count", 0) or 0) + 1
        entry["last_used_at"] = _now_iso()
        entry["mastery_score"] = _mastery_score(
            confidence=float(entry.get("confidence", 0.8) or 0.8),
            usage_count=entry["usage_count"],
            candidate_updates=int(entry.get("candidate_updates", 0) or 0),
            correction_count=int(entry.get("correction_count", 0) or 0),
        )
        entry["stage"] = _mastery_stage(entry["mastery_score"])
        skills[skill_name] = entry
        state["skills"] = skills
        state["updated_at"] = _now_iso()
        return state

    state = safe_read_modify_write_json(SKILL_REINFORCEMENT_PATH, _update)
    if not _found:
        return

    profile = _load_latest_profile()
    if profile is not None:
        knowledge_paths = _write_knowledge_docs(profile, state)
        safe_write_text(
            OWNER_KNOWLEDGE_SUMMARY_PATH,
            _render_knowledge_summary(profile, state, knowledge_paths),
        )
        build_knowledge_index(profile, state)
    safe_write_text(LEARNING_JOURNAL_PATH, _render_learning_journal(state))
    record_learning_signal(
        "skill_activation",
        "skills",
        skill_name,
        metadata={"sender_id": sender_id},
    )


def load_owner_knowledge_summary() -> str:
    if not OWNER_KNOWLEDGE_SUMMARY_PATH.exists():
        return ""
    try:
        return OWNER_KNOWLEDGE_SUMMARY_PATH.read_text(encoding="utf-8").strip()
    except Exception:
        return ""
