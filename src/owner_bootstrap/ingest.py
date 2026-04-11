"""
主用户认知蒸馏：素材采集、持久化与文件解析。
"""

from __future__ import annotations

import base64
import json
import shutil
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from src.config import MEMORY_DIR, SOUL_DIR
from src.owner_bootstrap.models import AtomicUnit, ClusteredUnit, ImportArtifact, ImportJob
from src.utils.safe_io import safe_write_json

BOOTSTRAP_DIR = MEMORY_DIR / "owner_bootstrap"
JOBS_DIR = BOOTSTRAP_DIR / "jobs"
SNAPSHOTS_DIR = BOOTSTRAP_DIR / "snapshots"
ACTIVE_JOBS_FILE = BOOTSTRAP_DIR / "active_jobs.json"
CORRECTIONS_FILE = BOOTSTRAP_DIR / "corrections.jsonl"
CANDIDATES_FILE = BOOTSTRAP_DIR / "candidates.jsonl"
CANDIDATES_CONSUMED_FILE = BOOTSTRAP_DIR / "candidates_consumed.jsonl"
LATEST_PROFILE_PATH = BOOTSTRAP_DIR / "latest_profile.json"
LATEST_SCORECARD_PATH = BOOTSTRAP_DIR / "latest_scorecard.json"
LATEST_EVIDENCE_DB_PATH = BOOTSTRAP_DIR / "evidence.sqlite3"
STATE_FILE = BOOTSTRAP_DIR / "state.json"
OWNER_SEED_PATH = SOUL_DIR / "owner_seed.md"
OWNER_PUBLIC_PATH = SOUL_DIR / "owner_public.md"

TEXT_EXTENSIONS = {".txt", ".md", ".json", ".jsonl"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
DOCX_EXTENSIONS = {".docx"}
PDF_EXTENSIONS = {".pdf"}
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | IMAGE_EXTENSIONS | DOCX_EXTENSIONS | PDF_EXTENSIONS


def ensure_bootstrap_dirs() -> None:
    for path in (BOOTSTRAP_DIR, JOBS_DIR, SNAPSHOTS_DIR):
        path.mkdir(parents=True, exist_ok=True)


def _job_dir(job_id: str) -> Path:
    return JOBS_DIR / job_id


def _job_file(job_id: str) -> Path:
    return _job_dir(job_id) / "job.json"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _now_tag() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{_now_tag()}_{uuid.uuid4().hex[:6]}"


def _connect_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS artifacts (
            artifact_id TEXT PRIMARY KEY,
            source_type TEXT NOT NULL,
            label TEXT NOT NULL,
            text TEXT NOT NULL DEFAULT '',
            path TEXT NOT NULL DEFAULT '',
            media_type TEXT NOT NULL DEFAULT 'text',
            privacy TEXT NOT NULL DEFAULT 'private',
            created_at TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS atomic_units (
            unit_id TEXT PRIMARY KEY,
            artifact_id TEXT NOT NULL,
            source_type TEXT NOT NULL,
            dimension TEXT NOT NULL,
            text TEXT NOT NULL,
            stance TEXT NOT NULL,
            confidence REAL NOT NULL,
            created_at TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS clusters (
            cluster_id TEXT PRIMARY KEY,
            dimension TEXT NOT NULL,
            summary TEXT NOT NULL,
            member_ids_json TEXT NOT NULL DEFAULT '[]',
            confidence REAL NOT NULL,
            conflict INTEGER NOT NULL DEFAULT 0,
            metadata_json TEXT NOT NULL DEFAULT '{}'
        );
        """
    )
    conn.commit()


def _artifact_from_row(row: sqlite3.Row) -> ImportArtifact:
    return ImportArtifact(
        artifact_id=row["artifact_id"],
        source_type=row["source_type"],
        label=row["label"],
        text=row["text"],
        path=row["path"],
        media_type=row["media_type"],
        privacy=row["privacy"],
        created_at=row["created_at"],
        metadata=json.loads(row["metadata_json"] or "{}"),
    )


def _atomic_from_row(row: sqlite3.Row) -> AtomicUnit:
    return AtomicUnit(
        unit_id=row["unit_id"],
        artifact_id=row["artifact_id"],
        source_type=row["source_type"],
        dimension=row["dimension"],
        text=row["text"],
        stance=row["stance"],
        confidence=float(row["confidence"]),
        created_at=row["created_at"],
        metadata=json.loads(row["metadata_json"] or "{}"),
    )


def _cluster_from_row(row: sqlite3.Row) -> ClusteredUnit:
    return ClusteredUnit(
        cluster_id=row["cluster_id"],
        dimension=row["dimension"],
        summary=row["summary"],
        member_ids=list(json.loads(row["member_ids_json"] or "[]")),
        confidence=float(row["confidence"]),
        conflict=bool(row["conflict"]),
        metadata=json.loads(row["metadata_json"] or "{}"),
    )


def create_import_job(owner_sender_id: str) -> ImportJob:
    ensure_bootstrap_dirs()
    job_id = _new_id("job")
    job_dir = _job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "inputs").mkdir(exist_ok=True)
    (job_dir / "images").mkdir(exist_ok=True)
    (job_dir / "outputs").mkdir(exist_ok=True)
    evidence_db_path = job_dir / "evidence.sqlite3"
    conn = _connect_db(evidence_db_path)
    try:
        _ensure_schema(conn)
    finally:
        conn.close()

    job = ImportJob(
        job_id=job_id,
        owner_sender_id=owner_sender_id,
        state="collecting",
        evidence_db_path=str(evidence_db_path),
        output_dir=str(job_dir / "outputs"),
    )
    save_import_job(job)
    set_active_job(owner_sender_id, job_id)
    return job


def save_import_job(job: ImportJob) -> None:
    ensure_bootstrap_dirs()
    job.touch()
    safe_write_json(_job_file(job.job_id), job.to_dict())


def load_import_job(job_id: str) -> ImportJob | None:
    raw = _read_json(_job_file(job_id))
    if not raw:
        return None
    return ImportJob.from_dict(raw)


def _load_active_jobs() -> dict[str, str]:
    raw = _read_json(ACTIVE_JOBS_FILE)
    return {str(k): str(v) for k, v in raw.items() if str(k) and str(v)}


def _save_active_jobs(data: dict[str, str]) -> None:
    ensure_bootstrap_dirs()
    safe_write_json(ACTIVE_JOBS_FILE, data)


def set_active_job(owner_sender_id: str, job_id: str) -> None:
    data = _load_active_jobs()
    data[owner_sender_id] = job_id
    _save_active_jobs(data)


def clear_active_job(owner_sender_id: str) -> None:
    data = _load_active_jobs()
    data.pop(owner_sender_id, None)
    _save_active_jobs(data)


def get_active_job(owner_sender_id: str) -> ImportJob | None:
    job_id = _load_active_jobs().get(owner_sender_id)
    if not job_id:
        return None
    return load_import_job(job_id)


def _execute(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> None:
    conn.execute(sql, params)
    conn.commit()


def refresh_job_counts(job: ImportJob) -> ImportJob:
    conn = _connect_db(Path(job.evidence_db_path))
    try:
        job.artifact_count = int(conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0])
        job.atomic_count = int(conn.execute("SELECT COUNT(*) FROM atomic_units").fetchone()[0])
        job.cluster_count = int(conn.execute("SELECT COUNT(*) FROM clusters").fetchone()[0])
        job.has_chat_history = bool(
            conn.execute(
                "SELECT 1 FROM artifacts WHERE source_type = 'chat' LIMIT 1"
            ).fetchone()
        )
        job.bootstrap_only = not job.has_chat_history
    finally:
        conn.close()
    save_import_job(job)
    return job


def add_artifact(job: ImportJob, artifact: ImportArtifact) -> ImportArtifact:
    conn = _connect_db(Path(job.evidence_db_path))
    try:
        _ensure_schema(conn)
        _execute(
            conn,
            """
            INSERT OR REPLACE INTO artifacts (
                artifact_id, source_type, label, text, path, media_type, privacy, created_at, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                artifact.artifact_id,
                artifact.source_type,
                artifact.label,
                artifact.text,
                artifact.path,
                artifact.media_type,
                artifact.privacy,
                artifact.created_at,
                json.dumps(artifact.metadata, ensure_ascii=False),
            ),
        )
    finally:
        conn.close()
    refresh_job_counts(job)
    return artifact


def replace_atomic_units(job: ImportJob, units: list[AtomicUnit]) -> None:
    conn = _connect_db(Path(job.evidence_db_path))
    try:
        _ensure_schema(conn)
        conn.execute("DELETE FROM atomic_units")
        conn.executemany(
            """
            INSERT INTO atomic_units (
                unit_id, artifact_id, source_type, dimension, text, stance, confidence, created_at, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    unit.unit_id,
                    unit.artifact_id,
                    unit.source_type,
                    unit.dimension,
                    unit.text,
                    unit.stance,
                    unit.confidence,
                    unit.created_at,
                    json.dumps(unit.metadata, ensure_ascii=False),
                )
                for unit in units
            ],
        )
        conn.commit()
    finally:
        conn.close()
    refresh_job_counts(job)


def replace_clusters(job: ImportJob, clusters: list[ClusteredUnit]) -> None:
    conn = _connect_db(Path(job.evidence_db_path))
    try:
        _ensure_schema(conn)
        conn.execute("DELETE FROM clusters")
        conn.executemany(
            """
            INSERT INTO clusters (
                cluster_id, dimension, summary, member_ids_json, confidence, conflict, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    cluster.cluster_id,
                    cluster.dimension,
                    cluster.summary,
                    json.dumps(cluster.member_ids, ensure_ascii=False),
                    cluster.confidence,
                    1 if cluster.conflict else 0,
                    json.dumps(cluster.metadata, ensure_ascii=False),
                )
                for cluster in clusters
            ],
        )
        conn.commit()
    finally:
        conn.close()
    refresh_job_counts(job)


def load_artifacts(job: ImportJob) -> list[ImportArtifact]:
    conn = _connect_db(Path(job.evidence_db_path))
    try:
        rows = conn.execute(
            "SELECT * FROM artifacts ORDER BY created_at ASC, artifact_id ASC"
        ).fetchall()
        return [_artifact_from_row(row) for row in rows]
    finally:
        conn.close()


def load_atomic_units(job: ImportJob) -> list[AtomicUnit]:
    conn = _connect_db(Path(job.evidence_db_path))
    try:
        rows = conn.execute(
            "SELECT * FROM atomic_units ORDER BY created_at ASC, unit_id ASC"
        ).fetchall()
        return [_atomic_from_row(row) for row in rows]
    finally:
        conn.close()


def load_clusters(job: ImportJob) -> list[ClusteredUnit]:
    conn = _connect_db(Path(job.evidence_db_path))
    try:
        rows = conn.execute(
            "SELECT * FROM clusters ORDER BY confidence DESC, cluster_id ASC"
        ).fetchall()
        return [_cluster_from_row(row) for row in rows]
    finally:
        conn.close()


def add_text_material(
    job: ImportJob,
    text: str,
    *,
    source_type: str,
    label: str,
    metadata: dict[str, Any] | None = None,
) -> ImportArtifact:
    artifact = ImportArtifact(
        artifact_id=_new_id("artifact"),
        source_type=source_type,
        label=label,
        text=text.strip(),
        media_type="text",
        privacy="private",
        metadata=metadata or {},
    )
    return add_artifact(job, artifact)


def _save_data_uri_image(job: ImportJob, image_source: str, label: str) -> Path:
    data = image_source
    suffix = ".png"
    if image_source.startswith("data:"):
        header, _, encoded = image_source.partition(",")
        data = encoded
        if "image/jpeg" in header:
            suffix = ".jpg"
        elif "image/webp" in header:
            suffix = ".webp"
        elif "image/gif" in header:
            suffix = ".gif"
    raw = base64.b64decode(data)
    target = _job_dir(job.job_id) / "images" / f"{_new_id(label)}{suffix}"
    target.write_bytes(raw)
    return target


def add_image_material(
    job: ImportJob,
    image_source: str,
    *,
    source_type: str,
    label: str,
    metadata: dict[str, Any] | None = None,
) -> ImportArtifact:
    path = image_source
    if image_source.startswith("data:"):
        path = str(_save_data_uri_image(job, image_source, label))
    artifact = ImportArtifact(
        artifact_id=_new_id("artifact"),
        source_type=source_type,
        label=label,
        path=path,
        media_type="image",
        privacy="private",
        metadata=metadata or {},
    )
    return add_artifact(job, artifact)


def _read_text_file(path: Path) -> str:
    if path.suffix.lower() == ".json":
        raw = json.loads(path.read_text(encoding="utf-8"))
        return json.dumps(raw, ensure_ascii=False, indent=2)
    if path.suffix.lower() == ".jsonl":
        lines = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                lines.append(json.dumps(json.loads(line), ensure_ascii=False))
            except Exception:
                lines.append(line)
        return "\n".join(lines)
    return path.read_text(encoding="utf-8")


def _read_docx_file(path: Path) -> str:
    from docx import Document

    doc = Document(str(path))
    parts = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    return "\n".join(parts)


def _read_pdf_file(job: ImportJob, path: Path) -> list[ImportArtifact]:
    try:
        import fitz
    except ImportError as e:
        raise RuntimeError("读取 PDF 需要安装 pymupdf") from e

    doc = fitz.open(path)
    artifacts: list[ImportArtifact] = []
    image_dir = _job_dir(job.job_id) / "images"
    image_dir.mkdir(parents=True, exist_ok=True)
    try:
        for page_index, page in enumerate(doc):
            text = page.get_text("text").strip()
            page_label = f"{path.name}#page-{page_index + 1}"
            if text:
                artifacts.append(
                    ImportArtifact(
                        artifact_id=_new_id("artifact"),
                        source_type="pdf",
                        label=page_label,
                        text=text,
                        path=str(path),
                        media_type="text",
                        metadata={"page": page_index + 1},
                    )
                )
                continue

            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
            image_path = image_dir / f"{path.stem}_page_{page_index + 1}.png"
            pix.save(str(image_path))
            artifacts.append(
                ImportArtifact(
                    artifact_id=_new_id("artifact"),
                    source_type="pdf",
                    label=page_label,
                    path=str(image_path),
                    media_type="image",
                    metadata={"page": page_index + 1, "pdf_path": str(path)},
                )
            )
    finally:
        doc.close()
    return artifacts


def import_from_path(job: ImportJob, raw_path: str) -> list[ImportArtifact]:
    path = Path(raw_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"路径不存在: {path}")

    imported: list[ImportArtifact] = []
    candidates = [path]
    if path.is_dir():
        candidates = [p for p in sorted(path.rglob("*")) if p.is_file()]

    for item in candidates:
        suffix = item.suffix.lower()
        if suffix not in SUPPORTED_EXTENSIONS:
            continue

        if suffix in TEXT_EXTENSIONS:
            imported.append(
                add_text_material(
                    job,
                    _read_text_file(item),
                    source_type="text",
                    label=str(item),
                    metadata={"path": str(item)},
                )
            )
        elif suffix in DOCX_EXTENSIONS:
            imported.append(
                add_text_material(
                    job,
                    _read_docx_file(item),
                    source_type="docx",
                    label=str(item),
                    metadata={"path": str(item)},
                )
            )
        elif suffix in PDF_EXTENSIONS:
            pdf_artifacts = _read_pdf_file(job, item)
            for artifact in pdf_artifacts:
                imported.append(add_artifact(job, artifact))
        elif suffix in IMAGE_EXTENSIONS:
            imported.append(
                add_image_material(
                    job,
                    str(item),
                    source_type="image",
                    label=str(item),
                    metadata={"path": str(item)},
                )
            )

    refresh_job_counts(job)
    return imported


def snapshot_current_outputs() -> Path:
    ensure_bootstrap_dirs()
    snapshot_dir = SNAPSHOTS_DIR / _now_tag()
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    for path in (
        OWNER_SEED_PATH,
        OWNER_PUBLIC_PATH,
        LATEST_PROFILE_PATH,
        LATEST_SCORECARD_PATH,
        LATEST_EVIDENCE_DB_PATH,
        STATE_FILE,
    ):
        if path.exists():
            shutil.copy2(path, snapshot_dir / path.name)
    return snapshot_dir


def save_state(data: dict[str, Any]) -> None:
    ensure_bootstrap_dirs()
    safe_write_json(STATE_FILE, data)


def load_state() -> dict[str, Any]:
    return _read_json(STATE_FILE)


def write_job_outputs(job: ImportJob, *, profile: dict[str, Any], scorecard: dict[str, Any]) -> None:
    output_dir = Path(job.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    profile_path = output_dir / "draft_profile.json"
    scorecard_path = output_dir / "scorecard.json"
    safe_write_json(profile_path, profile)
    safe_write_json(scorecard_path, scorecard)
    job.draft_profile_path = str(profile_path)
    job.scorecard_path = str(scorecard_path)
    save_import_job(job)


def load_candidates() -> list[dict[str, Any]]:
    """读取所有待消费的候选认知更新。"""
    if not CANDIDATES_FILE.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in CANDIDATES_FILE.read_text(encoding="utf-8").splitlines():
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


def take_candidates() -> list[dict[str, Any]]:
    """原子读取并清空候选认知更新，避免并发写入时丢信号。"""
    from src.utils.safe_io import safe_take_jsonl

    return safe_take_jsonl(CANDIDATES_FILE)


def archive_candidates(rows: list[dict[str, Any]]) -> None:
    """将已消费的候选记录归档到 candidates_consumed.jsonl。"""
    if not rows:
        return
    from src.utils.safe_io import safe_append_jsonl

    consumed_at = datetime.now().isoformat(timespec="seconds")
    for row in rows:
        archived = dict(row)
        archived["consumed_at"] = consumed_at
        safe_append_jsonl(CANDIDATES_CONSUMED_FILE, archived)
