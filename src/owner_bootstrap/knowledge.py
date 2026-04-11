"""
主用户专业知识库的智能切片、图谱索引与混合检索。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from src.config import llm_config
from src.owner_bootstrap.ingest import BOOTSTRAP_DIR
from src.owner_bootstrap.models import CognitiveProfile, CognitiveRule
from src.skills.loader import skill_registry
from src.utils.safe_io import safe_write_json

KNOWLEDGE_DIR = BOOTSTRAP_DIR / "knowledge"
OWNER_KNOWLEDGE_SUMMARY_PATH = BOOTSTRAP_DIR / "owner_knowledge.md"
KNOWLEDGE_CHUNKS_PATH = BOOTSTRAP_DIR / "knowledge_chunks.json"
KNOWLEDGE_GRAPH_PATH = BOOTSTRAP_DIR / "knowledge_graph.json"

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,6}|[A-Za-z]{2,}")
_CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_WORD_RE = re.compile(r"[A-Za-z]{2,}")
_CJK_SPLIT_RE = re.compile(r"(?:怎么做|怎么|如何|以及|还有|然后|最后|并且|并|和|与|及|先|再|后|[，。、！？；：\s]+)")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET_RE = re.compile(r"^(\s*[-*]\s+|\s*\d+\.\s+)")
_QUERY_MODE_HINTS = {
    "global": ("总体", "整体", "全局", "总览", "总结", "体系", "框架", "地图", "有哪些"),
    "skill": ("怎么", "如何", "步骤", "流程", "实操", "执行", "落地", "复盘", "排查", "SOP"),
}
_DOC_TYPE_PRIORS = {
    "global": {"summary": 0.26, "knowledge_domain": 0.12, "skill": 0.08},
    "local": {"summary": 0.08, "knowledge_domain": 0.18, "skill": 0.08},
    "skill": {"summary": 0.04, "knowledge_domain": 0.12, "skill": 0.24},
}
_LEVEL_PRIORS = {
    "global": {"section": 0.16, "detail": 0.08},
    "local": {"section": 0.12, "detail": 0.18},
    "skill": {"section": 0.10, "detail": 0.20},
}

_EMBEDDER = None
_EMBEDDER_FAILED = False
_INDEX_CACHE: tuple[int, int, dict[str, Any]] | None = None


@dataclass
class KnowledgeChunk:
    chunk_id: str
    source_name: str
    source_path: str
    doc_type: str
    title: str
    section_path: list[str]
    text: str
    level: str
    parent_id: str = ""
    prev_id: str = ""
    next_id: str = ""
    keywords: list[str] = field(default_factory=list)
    linked_skills: list[str] = field(default_factory=list)
    linked_domains: list[str] = field(default_factory=list)
    confidence: float = 0.7
    privacy: str = "public"
    embedding: list[float] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "KnowledgeChunk":
        return cls(
            chunk_id=str(data.get("chunk_id", "")),
            source_name=str(data.get("source_name", "")),
            source_path=str(data.get("source_path", "")),
            doc_type=str(data.get("doc_type", "knowledge_domain")),
            title=str(data.get("title", "")),
            section_path=list(data.get("section_path", []) or []),
            text=str(data.get("text", "")),
            level=str(data.get("level", "detail")),
            parent_id=str(data.get("parent_id", "")),
            prev_id=str(data.get("prev_id", "")),
            next_id=str(data.get("next_id", "")),
            keywords=list(data.get("keywords", []) or []),
            linked_skills=list(data.get("linked_skills", []) or []),
            linked_domains=list(data.get("linked_domains", []) or []),
            confidence=float(data.get("confidence", 0.7) or 0.7),
            privacy=str(data.get("privacy", "public") or "public"),
            embedding=[float(v) for v in list(data.get("embedding", []) or [])],
            metadata=dict(data.get("metadata", {}) or {}),
        )


def _clip(text: str, limit: int = 260) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _normalize_tokens(text: str, *, limit: int = 8) -> list[str]:
    seen: set[str] = set()
    items: list[str] = []

    def push(token: str) -> bool:
        token = token.strip().lower()
        if len(token) < 2 or token in seen:
            return False
        seen.add(token)
        items.append(token)
        return len(items) >= limit

    raw_text = text or ""
    for word in _ASCII_WORD_RE.findall(raw_text):
        if push(word):
            return items

    normalized_text = _CJK_SPLIT_RE.sub(" ", raw_text)
    for seq in _CJK_SEQ_RE.findall(normalized_text):
        seq = seq.strip()
        if len(seq) <= 2:
            if push(seq):
                return items
            continue
        max_n = min(6, len(seq))
        min_n = 3 if len(seq) >= 3 else 2
        for n in range(max_n, min_n - 1, -1):
            for idx in range(0, len(seq) - n + 1):
                if push(seq[idx: idx + n]):
                    return items
    return items


def _rule_file_name(rule: CognitiveRule) -> str:
    digest = hashlib.md5(rule.resolved_rule.encode("utf-8")).hexdigest()[:10]
    return f"domain_{digest}.md"


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _doc_title(path: Path, text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    return path.stem


def _markdown_sections(text: str, *, fallback_title: str) -> list[tuple[list[str], str]]:
    sections: list[tuple[list[str], str]] = []
    stack: list[tuple[int, str]] = [(1, fallback_title)]
    buffer: list[str] = []

    def flush() -> None:
        content = "\n".join(buffer).strip()
        if content:
            sections.append(([item[1] for item in stack], content))
        buffer.clear()

    for line in text.splitlines():
        match = _HEADING_RE.match(line.strip())
        if match:
            flush()
            level = len(match.group(1))
            title = match.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            continue
        buffer.append(line)

    flush()
    return sections


def _semantic_blocks(text: str) -> list[str]:
    lines = [line.rstrip() for line in text.splitlines()]
    raw_blocks: list[str] = []
    current: list[str] = []
    mode = "text"

    def flush() -> None:
        if current:
            raw_blocks.append("\n".join(current).strip())
            current.clear()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush()
            mode = "text"
            continue
        is_bullet = bool(_BULLET_RE.match(stripped))
        if current and is_bullet != (mode == "bullet"):
            flush()
        mode = "bullet" if is_bullet else "text"
        current.append(stripped)
    flush()

    blocks: list[str] = []
    for block in raw_blocks:
        if len(block) <= 360:
            blocks.append(block)
            continue
        sentences = [item.strip() for item in _SENTENCE_SPLIT_RE.split(block) if item.strip()]
        if len(sentences) <= 1:
            blocks.append(block)
            continue
        current_sentences: list[str] = []
        current_len = 0
        for sentence in sentences:
            extra = len(sentence) + (1 if current_sentences else 0)
            if current_sentences and current_len + extra > 260:
                blocks.append(" ".join(current_sentences).strip())
                current_sentences = [sentence]
                current_len = len(sentence)
            else:
                current_sentences.append(sentence)
                current_len += extra
        if current_sentences:
            blocks.append(" ".join(current_sentences).strip())
    return [item for item in blocks if item]


def _chunk_blocks(blocks: list[str], *, target_chars: int = 300, max_chars: int = 420) -> list[str]:
    if not blocks:
        return []

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    previous_block = ""

    for block in blocks:
        block_len = len(block)
        extra = block_len + (2 if current else 0)
        if current and (current_len + extra > max_chars or current_len >= target_chars):
            chunks.append("\n\n".join(current).strip())
            current = [previous_block, block] if previous_block and len(previous_block) < 120 else [block]
            current_len = sum(len(item) for item in current) + (2 if len(current) > 1 else 0)
        else:
            current.append(block)
            current_len += extra
        previous_block = block

    if current:
        chunks.append("\n\n".join(current).strip())
    return [item for item in chunks if item]


def _parent_excerpt(blocks: list[str], *, limit: int = 520) -> str:
    snippet = "\n\n".join(blocks[:3]).strip()
    return _clip(snippet, limit=limit)


def _chunk_id(seed: str) -> str:
    return hashlib.md5(seed.encode("utf-8")).hexdigest()[:16]


def _get_embedder():
    global _EMBEDDER, _EMBEDDER_FAILED
    if _EMBEDDER is not None:
        return _EMBEDDER
    if _EMBEDDER_FAILED:
        return None
    try:
        from sentence_transformers import SentenceTransformer

        _EMBEDDER = SentenceTransformer(llm_config.embedding_model)
        return _EMBEDDER
    except Exception:
        _EMBEDDER_FAILED = True
        return None


def _embed_texts(texts: list[str]) -> list[list[float]]:
    model = _get_embedder()
    if model is None or not texts:
        return [[] for _ in texts]
    try:
        vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        return [[float(value) for value in vector] for vector in vectors]
    except Exception:
        return [[] for _ in texts]


def _keyword_overlap(query_tokens: list[str], chunk: KnowledgeChunk) -> float:
    if not query_tokens:
        return 0.0
    haystack = " ".join(
        [
            chunk.title,
            *chunk.section_path,
            chunk.text,
            *chunk.linked_domains,
            *chunk.linked_skills,
        ]
    ).lower()
    overlap = len(set(query_tokens) & set(chunk.keywords))
    direct_hits = sum(1 for token in query_tokens if token in haystack)
    match_count = max(overlap, direct_hits)
    if match_count == 0:
        return 0.0
    phrase_bonus = 0.12 if any(token in haystack for token in query_tokens[:3]) else 0.0
    return min(1.0, match_count / max(len(query_tokens), 1) + phrase_bonus)


def _cosine(query_embedding: list[float], chunk_embedding: list[float]) -> float:
    if not query_embedding or not chunk_embedding or len(query_embedding) != len(chunk_embedding):
        return 0.0
    return max(0.0, sum(a * b for a, b in zip(query_embedding, chunk_embedding)))


def _query_mode(query: str) -> str:
    normalized = query.strip().lower()
    for mode, tokens in _QUERY_MODE_HINTS.items():
        if any(token in normalized for token in tokens):
            return mode
    return "local"


def _section_label(chunk: KnowledgeChunk) -> str:
    if not chunk.section_path:
        return chunk.title
    return " > ".join(chunk.section_path)


def _load_index() -> dict[str, Any]:
    global _INDEX_CACHE
    if not KNOWLEDGE_CHUNKS_PATH.exists() or not KNOWLEDGE_GRAPH_PATH.exists():
        return {"chunks": [], "graph": {}}

    chunk_mtime = KNOWLEDGE_CHUNKS_PATH.stat().st_mtime_ns
    graph_mtime = KNOWLEDGE_GRAPH_PATH.stat().st_mtime_ns
    if _INDEX_CACHE and _INDEX_CACHE[0] == chunk_mtime and _INDEX_CACHE[1] == graph_mtime:
        return _INDEX_CACHE[2]

    try:
        chunk_data = json.loads(KNOWLEDGE_CHUNKS_PATH.read_text(encoding="utf-8"))
        graph_data = json.loads(KNOWLEDGE_GRAPH_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"chunks": [], "graph": {}}

    data = {
        "chunks": [
            KnowledgeChunk.from_dict(item)
            for item in list(chunk_data.get("chunks", []) or [])
            if isinstance(item, dict)
        ],
        "graph": dict(graph_data.get("edges", {}) or {}),
    }
    _INDEX_CACHE = (chunk_mtime, graph_mtime, data)
    return data


def _collect_source_docs(profile: CognitiveProfile, reinforcement_state: dict[str, Any]) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    skills = dict(reinforcement_state.get("skills", {}) or {})
    knowledge_rules_by_file = {
        _rule_file_name(rule): rule
        for rule in profile.knowledge_domains
        if rule.resolved_rule
    }

    summary_text = _read_text(OWNER_KNOWLEDGE_SUMMARY_PATH)
    if summary_text.strip():
        docs.append(
            {
                "source_name": "owner_knowledge_summary",
                "source_path": str(OWNER_KNOWLEDGE_SUMMARY_PATH),
                "doc_type": "summary",
                "title": _doc_title(OWNER_KNOWLEDGE_SUMMARY_PATH, summary_text),
                "text": summary_text,
                "confidence": 0.95,
                "privacy": "private",
                "linked_skills": list(skills.keys())[:6],
                "linked_domains": [rule.resolved_rule for rule in profile.knowledge_domains[:8]],
            }
        )

    for path in sorted(KNOWLEDGE_DIR.glob("*.md")):
        text = _read_text(path)
        if not text.strip():
            continue
        rule = knowledge_rules_by_file.get(path.name)
        title = _doc_title(path, text)
        related_skills = [
            name
            for name, item in skills.items()
            if title in list(item.get("knowledge_refs", []) or [])
        ]
        docs.append(
            {
                "source_name": path.stem,
                "source_path": str(path),
                "doc_type": "knowledge_domain",
                "title": title,
                "text": text,
                "confidence": float(rule.confidence if rule else 0.78),
                "privacy": "public",
                "linked_skills": related_skills[:4],
                "linked_domains": [title],
            }
        )

    for skill in skill_registry.list_skills(status="active"):
        if skill.author != "owner_bootstrap":
            continue
        text = _read_text(skill.path)
        if not text.strip():
            continue
        info = dict(skills.get(skill.name, {}) or {})
        docs.append(
            {
                "source_name": skill.name,
                "source_path": str(skill.path),
                "doc_type": "skill",
                "title": skill.label or skill.name,
                "text": text,
                "confidence": float(info.get("confidence", 0.74) or 0.74),
                "privacy": "public",
                "linked_skills": [skill.name],
                "linked_domains": list(info.get("knowledge_refs", []) or []),
            }
        )

    return docs


def _build_chunks_for_doc(doc: dict[str, Any]) -> list[KnowledgeChunk]:
    source_path = Path(doc["source_path"])
    sections = _markdown_sections(doc["text"], fallback_title=doc["title"])
    chunks: list[KnowledgeChunk] = []
    previous_chunk_id = ""

    for section_idx, (section_path, section_text) in enumerate(sections):
        blocks = _semantic_blocks(section_text)
        if not blocks:
            continue

        parent_seed = f"{doc['source_name']}|section|{section_idx}|{'/'.join(section_path)}"
        parent_id = _chunk_id(parent_seed)
        parent_chunk = KnowledgeChunk(
            chunk_id=parent_id,
            source_name=doc["source_name"],
            source_path=str(source_path),
            doc_type=doc["doc_type"],
            title=doc["title"],
            section_path=section_path,
            text=_parent_excerpt(blocks),
            level="section",
            prev_id=previous_chunk_id,
            keywords=_normalize_tokens(" ".join([doc["title"], *section_path, _parent_excerpt(blocks)])),
            linked_skills=list(doc.get("linked_skills", []) or []),
            linked_domains=list(doc.get("linked_domains", []) or []),
            confidence=float(doc.get("confidence", 0.7) or 0.7),
            privacy=str(doc.get("privacy", "public") or "public"),
            metadata={"block_count": len(blocks)},
        )
        chunks.append(parent_chunk)
        if previous_chunk_id and chunks:
            chunks[-2].next_id = parent_id
        previous_chunk_id = parent_id

        detail_chunks = _chunk_blocks(blocks)
        local_prev = ""
        for detail_idx, detail_text in enumerate(detail_chunks):
            chunk_id = _chunk_id(f"{parent_id}|detail|{detail_idx}|{detail_text[:40]}")
            detail_chunk = KnowledgeChunk(
                chunk_id=chunk_id,
                source_name=doc["source_name"],
                source_path=str(source_path),
                doc_type=doc["doc_type"],
                title=doc["title"],
                section_path=section_path,
                text=detail_text,
                level="detail",
                parent_id=parent_id,
                prev_id=local_prev,
                keywords=_normalize_tokens(" ".join([doc["title"], *section_path, detail_text])),
                linked_skills=list(doc.get("linked_skills", []) or []),
                linked_domains=list(doc.get("linked_domains", []) or []),
                confidence=float(doc.get("confidence", 0.7) or 0.7),
                privacy=str(doc.get("privacy", "public") or "public"),
                metadata={"detail_index": detail_idx},
            )
            chunks.append(detail_chunk)
            if local_prev:
                chunks[-2].next_id = chunk_id
            local_prev = chunk_id
    return chunks


def _add_edge(edges: dict[str, list[dict[str, Any]]], source: str, target: str, edge_type: str, weight: float) -> None:
    if not source or not target or source == target:
        return
    edges.setdefault(source, []).append(
        {
            "target": target,
            "type": edge_type,
            "weight": round(weight, 4),
        }
    )


def _build_graph(chunks: list[KnowledgeChunk]) -> dict[str, list[dict[str, Any]]]:
    edges: dict[str, list[dict[str, Any]]] = {}
    by_id = {chunk.chunk_id: chunk for chunk in chunks}

    for chunk in chunks:
        if chunk.parent_id:
            _add_edge(edges, chunk.chunk_id, chunk.parent_id, "parent", 1.0)
            _add_edge(edges, chunk.parent_id, chunk.chunk_id, "child", 0.92)
        if chunk.prev_id:
            _add_edge(edges, chunk.chunk_id, chunk.prev_id, "sequence", 0.22)
        if chunk.next_id:
            _add_edge(edges, chunk.chunk_id, chunk.next_id, "sequence", 0.22)

    for idx, chunk in enumerate(chunks):
        for other in chunks[idx + 1:]:
            shared_keywords = len(set(chunk.keywords) & set(other.keywords))
            shared_domains = len(set(chunk.linked_domains) & set(other.linked_domains))
            shared_skills = len(set(chunk.linked_skills) & set(other.linked_skills))
            if shared_keywords < 2 and shared_domains == 0 and shared_skills == 0:
                continue
            weight = min(0.62, 0.1 + shared_keywords * 0.08 + shared_domains * 0.18 + shared_skills * 0.22)
            edge_type = "domain_link" if shared_domains or shared_skills else "keyword_link"
            _add_edge(edges, chunk.chunk_id, other.chunk_id, edge_type, weight)
            _add_edge(edges, other.chunk_id, chunk.chunk_id, edge_type, weight)

    for source, items in list(edges.items()):
        dedup: dict[str, dict[str, Any]] = {}
        for item in items:
            target = str(item["target"])
            existing = dedup.get(target)
            if not existing or float(item["weight"]) > float(existing["weight"]):
                dedup[target] = item
        edges[source] = sorted(dedup.values(), key=lambda item: float(item["weight"]), reverse=True)[:8]

    # 保证图里不会引用不存在的 chunk
    return {
        source: [item for item in items if item["target"] in by_id]
        for source, items in edges.items()
        if source in by_id
    }


def build_knowledge_index(profile: CognitiveProfile, reinforcement_state: dict[str, Any]) -> dict[str, Any]:
    BOOTSTRAP_DIR.mkdir(parents=True, exist_ok=True)
    KNOWLEDGE_DIR.mkdir(parents=True, exist_ok=True)

    docs = _collect_source_docs(profile, reinforcement_state)
    chunks: list[KnowledgeChunk] = []
    for doc in docs:
        chunks.extend(_build_chunks_for_doc(doc))

    embeddings = _embed_texts([chunk.text for chunk in chunks])
    for chunk, vector in zip(chunks, embeddings, strict=False):
        chunk.embedding = vector

    graph = _build_graph(chunks)
    safe_write_json(
        KNOWLEDGE_CHUNKS_PATH,
        {
            "updated_at": reinforcement_state.get("updated_at", ""),
            "chunks": [chunk.to_dict() for chunk in chunks],
        },
    )
    safe_write_json(
        KNOWLEDGE_GRAPH_PATH,
        {
            "updated_at": reinforcement_state.get("updated_at", ""),
            "edges": graph,
        },
    )

    global _INDEX_CACHE
    _INDEX_CACHE = None
    return {
        "knowledge_chunk_path": str(KNOWLEDGE_CHUNKS_PATH),
        "knowledge_graph_path": str(KNOWLEDGE_GRAPH_PATH),
        "knowledge_chunk_count": len(chunks),
        "knowledge_edge_count": sum(len(items) for items in graph.values()),
    }


def retrieve_owner_knowledge(
    query: str,
    *,
    include_private: bool,
    limit: int = 5,
) -> dict[str, Any]:
    query = (query or "").strip()
    if not query:
        return {"mode": "local", "items": [], "recommended_skills": []}

    data = _load_index()
    chunks = [
        chunk for chunk in data.get("chunks", [])
        if include_private or chunk.privacy != "private"
    ]
    if not chunks:
        return {"mode": "local", "items": [], "recommended_skills": []}

    graph = dict(data.get("graph", {}) or {})
    by_id = {chunk.chunk_id: chunk for chunk in chunks}
    query_tokens = _normalize_tokens(query, limit=10)
    query_mode = _query_mode(query)
    query_embedding = _embed_texts([query])[0]
    priors = _DOC_TYPE_PRIORS.get(query_mode, _DOC_TYPE_PRIORS["local"])
    level_priors = _LEVEL_PRIORS.get(query_mode, _LEVEL_PRIORS["local"])

    base_scores: dict[str, float] = {}
    for chunk in chunks:
        lexical = _keyword_overlap(query_tokens, chunk)
        semantic = _cosine(query_embedding, chunk.embedding)
        has_link_match = any(
            token in " ".join(chunk.linked_domains + chunk.linked_skills).lower()
            for token in query_tokens
        )
        signal_strength = max(lexical, semantic, 0.18 if has_link_match else 0.0)
        if signal_strength < 0.16:
            base_scores[chunk.chunk_id] = 0.0
            continue
        prior = priors.get(chunk.doc_type, 0.0) + level_priors.get(chunk.level, 0.0)
        prior = prior * min(1.0, 0.5 + signal_strength)
        link_bonus = 0.08 if has_link_match else 0.0
        confidence_bonus = min(0.12, chunk.confidence * 0.12)
        base_scores[chunk.chunk_id] = round(lexical * 0.42 + semantic * 0.36 + prior + link_bonus + confidence_bonus, 4)

    seed_ids = sorted(base_scores, key=base_scores.get, reverse=True)[:4]
    combined_scores = dict(base_scores)
    for seed_id in seed_ids:
        seed_score = base_scores.get(seed_id, 0.0)
        seed = by_id.get(seed_id)
        if not seed:
            continue
        if seed.parent_id and seed.parent_id in by_id:
            combined_scores[seed.parent_id] = max(
                combined_scores.get(seed.parent_id, 0.0),
                round(seed_score * 0.82, 4),
            )
        for edge in graph.get(seed_id, [])[:4]:
            target = edge.get("target", "")
            if target not in by_id:
                continue
            propagated = round(seed_score * float(edge.get("weight", 0.0)) * 0.52, 4)
            combined_scores[target] = max(combined_scores.get(target, 0.0), propagated)

    selected = sorted(
        (
            (chunk_id, score)
            for chunk_id, score in combined_scores.items()
            if chunk_id in by_id and score >= 0.12
        ),
        key=lambda item: item[1],
        reverse=True,
    )[: limit * 2]

    ordered_ids: list[str] = []
    seen: set[str] = set()
    for chunk_id, _ in selected:
        chunk = by_id[chunk_id]
        if chunk.parent_id and chunk.parent_id in by_id and chunk.parent_id not in seen:
            ordered_ids.append(chunk.parent_id)
            seen.add(chunk.parent_id)
        if chunk_id not in seen:
            ordered_ids.append(chunk_id)
            seen.add(chunk_id)
        if len(ordered_ids) >= limit:
            break

    items = [
        {
            "chunk_id": chunk_id,
            "score": round(combined_scores.get(chunk_id, 0.0), 4),
            "title": by_id[chunk_id].title,
            "section": _section_label(by_id[chunk_id]),
            "text": by_id[chunk_id].text,
            "doc_type": by_id[chunk_id].doc_type,
            "linked_skills": by_id[chunk_id].linked_skills,
            "linked_domains": by_id[chunk_id].linked_domains,
            "source_path": by_id[chunk_id].source_path,
        }
        for chunk_id in ordered_ids[:limit]
    ]

    recommended_skills: list[str] = []
    for item in items:
        for skill_name in item["linked_skills"]:
            if skill_name not in recommended_skills:
                recommended_skills.append(skill_name)
            if len(recommended_skills) >= 3:
                break
        if len(recommended_skills) >= 3:
            break

    return {
        "mode": query_mode,
        "items": items,
        "recommended_skills": recommended_skills,
    }
