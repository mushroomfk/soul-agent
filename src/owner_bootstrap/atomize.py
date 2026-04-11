"""
原子认知单元抽取。
优先使用确定性启发式，显式开启时再尝试 LLM 增强。
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import datetime

from src.owner_bootstrap.ingest import load_artifacts, replace_atomic_units
from src.owner_bootstrap.models import AtomicUnit, ImportArtifact, ImportJob
from src.utils.logger import logger

_USE_LLM = os.getenv("OWNER_BOOTSTRAP_USE_LLM", "").lower() in {"1", "true", "yes"}
_CJK_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{1,6}|[A-Za-z]{2,}")

_DIMENSION_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("identity", ("我是", "我叫", "身份", "角色", "定位", "职责")),
    ("value_hierarchy", ("原则", "底线", "必须", "不能", "不要", "永远", "优先", "忠于")),
    ("reasoning_patterns", ("先", "再", "逻辑", "前提", "拆", "推演", "论证", "假设", "反证")),
    ("decision_policies", ("如果", "当", "遇到", "就", "止损", "升级", "拒绝", "判断")),
    ("style_surface", ("语气", "表达", "说话", "简洁", "直接", "先说结论", "称呼", "措辞")),
    ("knowledge_domains", ("擅长", "熟悉", "领域", "知识", "技能", "经验", "方法论", "框架")),
    ("repeatable_playbooks", ("步骤", "流程", "第一步", "第二步", "先做", "然后", "最后")),
    ("anti_patterns", ("避免", "别", "不要", "忌讳", "不像我", "不是我的风格")),
]

_SOURCE_BASE_CONFIDENCE = {
    "correction": 0.98,
    "chat": 0.76,
    "text": 0.82,
    "docx": 0.84,
    "pdf": 0.8,
    "image": 0.62,
}

_GENERIC_SEGMENTS = {
    "好的", "嗯", "知道了", "收到", "谢谢", "可以", "没问题", "待补充", "无",
}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _split_segments(text: str) -> list[str]:
    candidates: list[str] = []
    for block in re.split(r"\n{2,}", text):
        block = block.strip()
        if not block:
            continue
        if re.search(r"^\d+\.\s+", block, flags=re.MULTILINE):
            candidates.append(block)
            continue
        for line in block.splitlines():
            line = line.strip().lstrip("-*").strip()
            if not line:
                continue
            pieces = re.split(r"[。！？；;]\s*", line)
            for piece in pieces:
                piece = piece.strip()
                if piece:
                    candidates.append(piece)

    uniq: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        normalized = re.sub(r"\s+", " ", item)
        if normalized not in seen and normalized not in _GENERIC_SEGMENTS and len(normalized) >= 6:
            uniq.append(normalized)
            seen.add(normalized)
    return uniq


def _detect_dimension(segment: str) -> tuple[str | None, float]:
    if any(token in segment for token in ("不像我", "不是我的风格", "空泛安慰", "避免", "忌讳")):
        return "anti_patterns", 0.9
    if any(token in segment for token in ("止损", "升级处理", "升级", "判断", "拒绝")):
        return "decision_policies", 0.86
    if any(token in segment for token in ("原则", "底线", "必须", "永远", "优先")):
        return "value_hierarchy", 0.9
    if any(token in segment for token in ("表达", "语气", "说话", "措辞", "先说结论", "称呼", "偏好")):
        return "style_surface", 0.88
    if any(token in segment for token in ("擅长", "熟悉", "领域", "技能", "方法论", "框架")):
        return "knowledge_domains", 0.84
    if any(token in segment for token in ("步骤", "流程", "第一步", "第二步", "最后")):
        return "repeatable_playbooks", 0.82
    if any(token in segment for token in ("逻辑", "前提", "拆", "推理", "反证", "证据")):
        return "reasoning_patterns", 0.84
    best_dim = None
    best_score = 0.0
    for dim, patterns in _DIMENSION_PATTERNS:
        hits = sum(1 for p in patterns if p in segment)
        if hits:
            score = min(0.35 + hits * 0.14, 0.92)
            if score > best_score:
                best_dim = dim
                best_score = score

    if not best_dim and re.search(r"^\d+\.", segment):
        return "repeatable_playbooks", 0.7
    if not best_dim and "我" in segment and len(segment) < 40:
        return "identity", 0.42
    return best_dim, best_score


def _detect_stance(artifact: ImportArtifact, segment: str) -> str:
    if artifact.source_type == "correction":
        return "declared_self"
    if artifact.source_type == "chat":
        return "observed_pattern"
    if any(token in segment for token in ("我觉得", "我会", "我一般", "我的", "我更")):
        return "declared_self"
    return "observed_pattern"


def _clip(text: str, limit: int = 220) -> str:
    normalized = re.sub(r"\s+", " ", text).strip()
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 1] + "…"


async def _extract_via_llm(artifact: ImportArtifact) -> list[AtomicUnit]:
    if not _USE_LLM or not artifact.text.strip():
        return []
    try:
        from src.config import get_async_llm_client, llm_config
        from src.utils.json_repair import extract_json_from_llm

        client = get_async_llm_client(llm_config.json_model)
        prompt = (
            "从以下主用户材料中提取最小认知单元。"
            "每条必须包含 dimension(identity/value_hierarchy/reasoning_patterns/"
            "decision_policies/style_surface/knowledge_domains/repeatable_playbooks/anti_patterns)、"
            "stance(declared_self/observed_pattern)、text、confidence。"
            "严格输出 JSON 数组。"
        )
        resp = await client.chat.completions.create(
            model=llm_config.json_model,
            messages=[
                {"role": "system", "content": prompt},
                {"role": "user", "content": artifact.text[:4000]},
            ],
            max_tokens=1200,
            temperature=0.2,
        )
        parsed = extract_json_from_llm((resp.choices[0].message.content or "").strip())
        if not isinstance(parsed, list):
            return []

        units: list[AtomicUnit] = []
        for item in parsed:
            if not isinstance(item, dict):
                continue
            dim = str(item.get("dimension", "")).strip()
            text = str(item.get("text", "")).strip()
            if not dim or not text:
                continue
            units.append(
                AtomicUnit(
                    unit_id=f"unit_{uuid.uuid4().hex[:10]}",
                    artifact_id=artifact.artifact_id,
                    source_type=artifact.source_type,
                    dimension=dim,
                    text=_clip(text, 260),
                    stance=str(item.get("stance", "observed_pattern")),
                    confidence=float(item.get("confidence", 0.7) or 0.7),
                    created_at=_now_iso(),
                    metadata={"extracted_by": "llm"},
                )
            )
        return units
    except Exception as e:
        logger.debug(f"主用户蒸馏 LLM 提取失败，回退启发式: {e}")
        return []


async def _describe_image(path: str, label: str) -> str:
    if not _USE_LLM:
        return label
    try:
        from src.capabilities.vision import analyze_image

        result = await analyze_image(
            path,
            "请提取图片中的可读文本、结构化要点，以及能体现说话风格、价值观、思维方式、擅长知识技能的线索。",
        )
        return result or label
    except Exception as e:
        logger.debug(f"图片素材认知提取失败，回退文件名: {e}")
        return label


async def _units_from_artifact(artifact: ImportArtifact) -> list[AtomicUnit]:
    if artifact.media_type == "image":
        image_text = await _describe_image(artifact.path, artifact.label)
        # 非 LLM 模式下只拿到文件名，无法提取认知单元，跳过
        if image_text == artifact.label and len(image_text.strip()) < 6:
            logger.debug(f"跳过图片素材（非 LLM 模式下无法提取认知单元）: {artifact.label}")
            return []
        artifact = ImportArtifact.from_dict({
            **artifact.to_dict(),
            "text": image_text,
        })

    llm_units = await _extract_via_llm(artifact)
    if llm_units:
        return llm_units

    segments = _split_segments(artifact.text)
    units: list[AtomicUnit] = []
    for segment in segments:
        dimension, confidence_boost = _detect_dimension(segment)
        if not dimension:
            continue
        base = _SOURCE_BASE_CONFIDENCE.get(artifact.source_type, 0.68)
        confidence = min(base + confidence_boost * 0.35, 0.98)
        if dimension == "anti_patterns" and artifact.source_type == "correction":
            confidence = max(confidence, 0.95)
        units.append(
            AtomicUnit(
                unit_id=f"unit_{uuid.uuid4().hex[:10]}",
                artifact_id=artifact.artifact_id,
                source_type=artifact.source_type,
                dimension=dimension,
                text=_clip(segment, 260),
                stance=_detect_stance(artifact, segment),
                confidence=round(confidence, 4),
                created_at=_now_iso(),
                metadata={
                    "label": artifact.label,
                    "path": artifact.path,
                    "token_count": len(_CJK_TOKEN_RE.findall(segment)),
                    "extracted_by": "heuristic",
                },
            )
        )
    return units


async def atomize_job(job: ImportJob) -> list[AtomicUnit]:
    artifacts = load_artifacts(job)
    units: list[AtomicUnit] = []
    for artifact in artifacts:
        if artifact.media_type == "text" and not artifact.text.strip():
            continue
        units.extend(await _units_from_artifact(artifact))

    replace_atomic_units(job, units)
    return units
