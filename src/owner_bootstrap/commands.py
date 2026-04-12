"""
主用户认知蒸馏命令路由。
"""

from __future__ import annotations

import shlex
from typing import Any

from src.config import is_primary_sender_id
from src.owner_bootstrap.atomize import atomize_job
from src.owner_bootstrap.cluster import cluster_job
from src.owner_bootstrap.compile import (
    apply_built_job,
    load_latest_profile,
    record_correction,
    write_compiled_outputs,
)
from src.owner_bootstrap.ingest import (
    LATEST_PROFILE_PATH,
    create_import_job,
    add_image_material,
    add_text_material,
    clear_active_job,
    get_active_job,
    import_from_path,
    refresh_job_counts,
    save_import_job,
    write_job_outputs,
)
from src.owner_bootstrap.models import CognitiveRule
from src.owner_bootstrap.reinforcement import materialize_owner_capabilities
from src.owner_bootstrap.score import build_scorecard
from src.owner_bootstrap.synthesize import merge_corrections_into_profile, synthesize_profile
from src.utils.safe_io import safe_write_json

OWNER_IMPORT_PREFIX = "/owner-import"
OWNER_CORRECT_PREFIX = "/owner-correct"


def is_owner_bootstrap_command(content: str) -> bool:
    normalized = " ".join((content or "").strip().split())
    return normalized.startswith(OWNER_IMPORT_PREFIX) or normalized.startswith(OWNER_CORRECT_PREFIX)


def _deny() -> dict[str, Any]:
    return {"text": "这个命令只开放给主用户私聊使用。", "images": []}


def _job_summary(job) -> str:
    return (
        f"任务: `{job.job_id}`\n"
        f"状态: `{job.state}`\n"
        f"素材: {job.artifact_count} 条\n"
        f"原子单元: {job.atomic_count} 条\n"
        f"聚类: {job.cluster_count} 个\n"
        f"bootstrap_only: {'是' if job.bootstrap_only else '否'}"
    )


async def _build_job(job):
    refresh_job_counts(job)
    if job.artifact_count == 0:
        raise RuntimeError("当前导入任务还没有任何素材。先发文本/图片，或执行 `/owner-import add-path <绝对路径>`。")

    job.touch(state="parsing")
    save_import_job(job)

    job.touch(state="atomizing")
    save_import_job(job)
    await atomize_job(job)

    job.touch(state="clustering")
    save_import_job(job)
    cluster_job(job)

    job.touch(state="synthesizing")
    save_import_job(job)
    profile = await synthesize_profile(job)

    job.touch(state="scoring")
    save_import_job(job)
    scorecard = await build_scorecard(job, profile)
    write_compiled_outputs(profile, job.output_dir)
    write_job_outputs(job, profile=profile.to_dict(), scorecard=scorecard)

    job.touch(state="built")
    save_import_job(job)
    return profile, scorecard


def _make_correction_rule(text: str) -> CognitiveRule:
    from src.owner_bootstrap.models import EvidenceItem

    lowered = text.lower()
    dimension = "value_hierarchy"
    if any(token in lowered for token in ("语气", "表达", "措辞", "先说结论", "直接")):
        dimension = "style_surface"
    elif any(token in lowered for token in ("思路", "逻辑", "前提", "推理", "先")):
        dimension = "reasoning_patterns"
    elif any(token in lowered for token in ("决策", "取舍", "判断", "止损", "升级")):
        dimension = "decision_policies"
    elif any(token in lowered for token in ("擅长", "领域", "知识", "技能")):
        dimension = "knowledge_domains"
    elif any(token in lowered for token in ("不要", "别", "不像我", "不是我的")):
        dimension = "anti_patterns"

    evidence = EvidenceItem(
        source_type="correction",
        source_id="manual_correction",
        snippet=text,
        dimension=dimension,
        confidence=0.98,
        recency_score=1.0,
        privacy="private",
    )
    return CognitiveRule(
        rule_id="correction_rule",
        dimension=dimension,
        summary=text,
        declared_self=[text],
        resolved_rule=text,
        confidence=0.98,
        priority=0.95,
        evidence=[evidence],
        metadata={"from_correction": True},
    )


async def _apply_direct_correction(sender_id: str, text: str) -> dict[str, Any]:
    record_correction(text, sender_id=sender_id)
    profile = load_latest_profile()
    if profile is None:
        return {"text": "已记录纠偏，但当前还没有稳定认知底座。先完成一次 `/owner-import build` + `/owner-import apply`。", "images": []}

    profile = merge_corrections_into_profile(profile, [_make_correction_rule(text)])
    from src.owner_bootstrap.compile import OWNER_PUBLIC_PATH, OWNER_SEED_PATH

    safe_write_json(LATEST_PROFILE_PATH, profile.to_dict())
    seed_path, public_path = write_compiled_outputs(profile, OWNER_SEED_PATH.parent)
    if seed_path != OWNER_SEED_PATH:
        OWNER_SEED_PATH.write_text(seed_path.read_text(encoding="utf-8"), encoding="utf-8")
    if public_path != OWNER_PUBLIC_PATH:
        OWNER_PUBLIC_PATH.write_text(public_path.read_text(encoding="utf-8"), encoding="utf-8")
    capability_outputs = materialize_owner_capabilities(profile)
    return {
        "text": (
            "已写入主用户纠偏，并完成局部重编译。\n\n"
            f"强化技能: {capability_outputs['skill_count']} 个\n"
            f"知识文档: {capability_outputs['knowledge_doc_count']} 份"
        ),
        "images": [],
    }


async def _capture_collecting_material(sender_id: str, content: str, msg_type: str, images: list[str]) -> dict[str, Any] | None:
    job = get_active_job(sender_id)
    if not job or job.state != "collecting":
        return None

    captured = 0
    if images:
        for idx, image in enumerate(images):
            add_image_material(
                job,
                image,
                source_type="image",
                label=f"chat_image_{idx + 1}",
                metadata={"msg_type": msg_type},
            )
            captured += 1

    clean_text = (content or "").strip()
    placeholders = {
        "请帮我分析这张图片",
        "请帮我分析这个视频",
        "收到！文件能力正在成长中，目前支持文字、图片和视频～",
    }
    if clean_text and clean_text not in placeholders and not clean_text.startswith("/"):
        add_text_material(
            job,
            clean_text,
            source_type="chat",
            label="chat_message",
            metadata={"msg_type": msg_type},
        )
        captured += 1

    if captured == 0:
        return {"text": f"导入任务已激活，但这条消息没有可采集素材。\n\n{_job_summary(refresh_job_counts(job))}", "images": []}

    job = refresh_job_counts(job)
    return {
        "text": (
            f"已采集 {captured} 条导入素材。\n\n"
            f"{_job_summary(job)}\n\n"
            "继续发资料，或执行 `/owner-import build` 开始蒸馏。"
        ),
        "images": [],
    }


async def maybe_handle_owner_bootstrap_interaction(
    *,
    sender_id: str,
    chat_id: str,
    content: str,
    chat_type: str,
    msg_type: str,
    images: list[str] | None = None,
) -> dict[str, Any] | None:
    images = images or []
    normalized = (content or "").strip()
    if normalized.startswith("/owner-") and (chat_type != "p2p" or not is_primary_sender_id(sender_id)):
        return _deny()

    if not normalized.startswith("/owner-"):
        return await _capture_collecting_material(sender_id, content, msg_type, images)

    if normalized.startswith(OWNER_CORRECT_PREFIX):
        text = normalized[len(OWNER_CORRECT_PREFIX):].strip()
        if not text:
            return {"text": "请在 `/owner-correct` 后面直接写纠偏内容。", "images": []}
        active_job = get_active_job(sender_id)
        if active_job and active_job.state == "collecting":
            add_text_material(
                active_job,
                text,
                source_type="correction",
                label="manual_correction",
                metadata={"chat_id": chat_id},
            )
            refresh_job_counts(active_job)
            return {"text": "已记入当前导入任务的纠偏素材。", "images": []}
        return await _apply_direct_correction(sender_id, text)

    try:
        args = shlex.split(normalized)
    except ValueError as e:
        return {"text": f"命令解析失败: {e}", "images": []}

    action = args[1] if len(args) > 1 else ""
    if action == "start":
        job = create_import_job(sender_id)
        return {
            "text": (
                f"已创建主用户导入任务：`{job.job_id}`。\n\n"
                "接下来直接给我发文本/图片，或执行 `/owner-import add-path <绝对路径>` 导入本地素材。"
            ),
            "images": [],
        }

    active_job = get_active_job(sender_id)
    if not active_job:
        return {"text": "当前没有激活的导入任务。先执行 `/owner-import start`。", "images": []}

    if action == "add-path":
        if len(args) < 3:
            return {"text": "请提供绝对路径，例如 `/owner-import add-path /abs/path/to/materials`。", "images": []}
        imported = import_from_path(active_job, args[2])
        active_job = refresh_job_counts(active_job)
        return {
            "text": f"已导入 {len(imported)} 条本地素材。\n\n{_job_summary(active_job)}",
            "images": [],
        }

    if action == "build":
        profile, scorecard = await _build_job(active_job)
        return {
            "text": (
                "主用户认知蒸馏已完成。\n\n"
                f"{_job_summary(refresh_job_counts(active_job))}\n\n"
                f"总分: {scorecard['scores']['total']:.2f}\n"
                f"reasoning_match: {scorecard['scores']['reasoning_match']:.2f}\n"
                f"decision_match: {scorecard['scores']['decision_match']:.2f}\n"
                f"value_match: {scorecard['scores']['value_match']:.2f}\n"
                f"style_match: {scorecard['scores']['style_match']:.2f}\n"
                f"fact_consistency: {scorecard['scores']['fact_consistency']:.2f}\n"
                f"可应用: {'是' if scorecard.get('allow_apply') else '否'}\n"
                f"稳定规则: {profile.stable_rule_count()} 条"
            ),
            "images": [],
        }

    if action == "apply":
        if active_job.state not in {"built", "applied"}:
            await _build_job(active_job)
            active_job = refresh_job_counts(active_job)
        result = apply_built_job(active_job)
        active_job.touch(state="applied")
        save_import_job(active_job)
        return {
            "text": (
                "主用户认知底座已生效。\n\n"
                f"{_job_summary(active_job)}\n\n"
                f"稳定产物:\n- {result['owner_seed_path']}\n- {result['owner_public_path']}\n- {result['latest_profile_path']}\n"
                f"- {result['knowledge_summary_path']}\n- {result['reinforcement_path']}\n"
                f"- {result['knowledge_chunk_path']}\n- {result['knowledge_graph_path']}\n\n"
                f"沉淀技能: {result['skill_count']} 个\n"
                f"知识文档: {result['knowledge_doc_count']} 份\n"
                f"知识切片: {result['knowledge_chunk_count']} 个\n"
                f"知识边: {result['knowledge_edge_count']} 条"
            ),
            "images": [],
        }

    if action == "status":
        active_job = refresh_job_counts(active_job)
        extra = []
        if active_job.draft_profile_path:
            extra.append(f"draft_profile: {active_job.draft_profile_path}")
        if active_job.scorecard_path:
            extra.append(f"scorecard: {active_job.scorecard_path}")
        suffix = "\n" + "\n".join(extra) if extra else ""
        return {"text": _job_summary(active_job) + suffix, "images": []}

    if action == "cancel":
        active_job.touch(state="cancelled")
        save_import_job(active_job)
        clear_active_job(sender_id)
        return {"text": f"已取消导入任务 `{active_job.job_id}`。", "images": []}

    return {
        "text": (
            "未识别 owner-import 命令。\n"
            "可用命令：`/owner-import start`、`/owner-import add-path <绝对路径>`、"
            "`/owner-import build`、`/owner-import apply`、`/owner-import status`、"
            "`/owner-import cancel`、`/owner-correct <内容>`。"
        ),
        "images": [],
    }
