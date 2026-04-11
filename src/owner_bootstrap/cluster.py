"""
认知单元聚类。
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict

from src.owner_bootstrap.ingest import load_atomic_units, replace_clusters
from src.owner_bootstrap.models import AtomicUnit, ClusteredUnit, ImportJob

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{1,5}|[A-Za-z]{2,}")
_STOPWORDS = {
    "这个", "那个", "我们", "他们", "以及", "一个", "一种", "因为", "所以",
    "然后", "就是", "如果", "但是", "而且", "自己", "你要", "不要", "需要",
}


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS}


def _similarity(a: str, b: str) -> float:
    ta = _tokens(a)
    tb = _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(len(ta | tb), 1)


def _summary(units: list[AtomicUnit]) -> str:
    if not units:
        return ""
    ranked = sorted(
        units,
        key=lambda u: (u.confidence, len(u.text), u.text.count("我")),
        reverse=True,
    )
    return ranked[0].text


def cluster_job(job: ImportJob) -> list[ClusteredUnit]:
    units = load_atomic_units(job)
    by_dimension: dict[str, list[list[AtomicUnit]]] = defaultdict(list)

    for unit in units:
        groups = by_dimension[unit.dimension]
        placed = False
        for group in groups:
            if _similarity(unit.text, group[0].text) >= 0.42:
                group.append(unit)
                placed = True
                break
        if not placed:
            groups.append([unit])

    clusters: list[ClusteredUnit] = []
    for dimension, groups in by_dimension.items():
        for group in groups:
            declared = {item.text for item in group if item.stance == "declared_self"}
            observed = {item.text for item in group if item.stance == "observed_pattern"}
            # 全对比较：declared × observed 所有组合的平均相似度
            conflict = False
            if declared and observed:
                pair_sims = [_similarity(d, o) for d in declared for o in observed]
                avg_sim = sum(pair_sims) / len(pair_sims)
                conflict = avg_sim < 0.18
            confidence = round(sum(item.confidence for item in group) / len(group), 4)
            clusters.append(
                ClusteredUnit(
                    cluster_id=f"cluster_{uuid.uuid4().hex[:10]}",
                    dimension=dimension,
                    summary=_summary(group),
                    member_ids=[item.unit_id for item in group],
                    confidence=confidence,
                    conflict=conflict,
                    metadata={
                        "member_count": len(group),
                        "declared_count": len(declared),
                        "observed_count": len(observed),
                    },
                )
            )

    clusters.sort(key=lambda item: (item.confidence, len(item.member_ids)), reverse=True)
    replace_clusters(job, clusters)
    return clusters
