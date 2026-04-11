from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import fitz
from docx import Document

from src import config
from src.agent import soul_agent
from src.owner_bootstrap import commands, compile as ob_compile, ingest, provider, reinforcement, knowledge, knowledge_provider
from src.owner_bootstrap.provider import OwnerCognitionProvider
from src.pipeline import ChatContext
from src.skills import loader


def _run(coro):
    return asyncio.run(coro)


def _tiny_png_bytes() -> bytes:
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9sX8XWQAAAAASUVORK5CYII="
    )


def _patch_bootstrap_paths(monkeypatch, tmp_path: Path) -> None:
    bootstrap_dir = tmp_path / "memory" / "owner_bootstrap"
    jobs_dir = bootstrap_dir / "jobs"
    snapshots_dir = bootstrap_dir / "snapshots"
    soul_dir = tmp_path / "soul"
    ai_generated_dir = soul_dir / "ai_generated"
    skills_dir = ai_generated_dir / "skills"
    latest_profile = bootstrap_dir / "latest_profile.json"
    latest_scorecard = bootstrap_dir / "latest_scorecard.json"
    latest_evidence = bootstrap_dir / "evidence.sqlite3"
    state_file = bootstrap_dir / "state.json"
    corrections_file = bootstrap_dir / "corrections.jsonl"
    owner_seed = soul_dir / "owner_seed.md"
    owner_public = soul_dir / "owner_public.md"

    for path in (bootstrap_dir, jobs_dir, snapshots_dir, soul_dir, ai_generated_dir, skills_dir):
        path.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "PRIMARY_SENDER_IDS", ("owner",))
    monkeypatch.setattr(config, "SKILLS_DIR", skills_dir)

    monkeypatch.setattr(ingest, "BOOTSTRAP_DIR", bootstrap_dir)
    monkeypatch.setattr(ingest, "JOBS_DIR", jobs_dir)
    monkeypatch.setattr(ingest, "SNAPSHOTS_DIR", snapshots_dir)
    monkeypatch.setattr(ingest, "LATEST_PROFILE_PATH", latest_profile)
    monkeypatch.setattr(ingest, "LATEST_SCORECARD_PATH", latest_scorecard)
    monkeypatch.setattr(ingest, "LATEST_EVIDENCE_DB_PATH", latest_evidence)
    monkeypatch.setattr(ingest, "STATE_FILE", state_file)
    monkeypatch.setattr(ingest, "OWNER_SEED_PATH", owner_seed)
    monkeypatch.setattr(ingest, "OWNER_PUBLIC_PATH", owner_public)
    monkeypatch.setattr(ingest, "CORRECTIONS_FILE", corrections_file)

    monkeypatch.setattr(ob_compile, "BOOTSTRAP_DIR", bootstrap_dir)
    monkeypatch.setattr(ob_compile, "LATEST_PROFILE_PATH", latest_profile)
    monkeypatch.setattr(ob_compile, "LATEST_SCORECARD_PATH", latest_scorecard)
    monkeypatch.setattr(ob_compile, "LATEST_EVIDENCE_DB_PATH", latest_evidence)
    monkeypatch.setattr(ob_compile, "OWNER_SEED_PATH", owner_seed)
    monkeypatch.setattr(ob_compile, "OWNER_PUBLIC_PATH", owner_public)

    monkeypatch.setattr(commands, "LATEST_PROFILE_PATH", latest_profile)
    monkeypatch.setattr(provider, "OWNER_SEED_PATH", owner_seed)
    monkeypatch.setattr(provider, "OWNER_PUBLIC_PATH", owner_public)
    monkeypatch.setattr(reinforcement, "BOOTSTRAP_DIR", bootstrap_dir)
    monkeypatch.setattr(reinforcement, "KNOWLEDGE_DIR", bootstrap_dir / "knowledge")
    monkeypatch.setattr(reinforcement, "OWNER_KNOWLEDGE_SUMMARY_PATH", bootstrap_dir / "owner_knowledge.md")
    monkeypatch.setattr(reinforcement, "SKILL_REINFORCEMENT_PATH", bootstrap_dir / "skill_reinforcement.json")
    monkeypatch.setattr(reinforcement, "LEARNING_SIGNALS_PATH", bootstrap_dir / "learning_signals.jsonl")
    monkeypatch.setattr(reinforcement, "LEARNING_JOURNAL_PATH", bootstrap_dir / "learning_journal.md")
    monkeypatch.setattr(reinforcement, "SKILLS_DIR", skills_dir)
    monkeypatch.setattr(reinforcement, "rebuild_index", lambda: None)
    monkeypatch.setattr(knowledge, "BOOTSTRAP_DIR", bootstrap_dir)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", bootstrap_dir / "knowledge")
    monkeypatch.setattr(knowledge, "OWNER_KNOWLEDGE_SUMMARY_PATH", bootstrap_dir / "owner_knowledge.md")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_CHUNKS_PATH", bootstrap_dir / "knowledge_chunks.json")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_GRAPH_PATH", bootstrap_dir / "knowledge_graph.json")
    monkeypatch.setattr(knowledge, "_EMBEDDER", None)
    monkeypatch.setattr(knowledge, "_EMBEDDER_FAILED", True)
    monkeypatch.setattr(knowledge, "_INDEX_CACHE", None)
    monkeypatch.setattr(loader, "SKILLS_DIR", skills_dir)
    loader.skill_registry._usage_file = skills_dir / "_usage.jsonl"
    loader.skill_registry.reload()


def _create_materials(root: Path) -> Path:
    materials = root / "materials"
    materials.mkdir(parents=True, exist_ok=True)

    (materials / "values.txt").write_text(
        "我的原则是先判断逻辑，再决定是否共情，不要无脑安慰。\n"
        "遇到高风险信息时，优先止损，再决定是否升级处理。",
        encoding="utf-8",
    )

    docx_path = materials / "skills.docx"
    doc = Document()
    doc.add_paragraph("我擅长小红书运营、内容策略、选题框架与数据复盘。")
    doc.add_paragraph("我的表达偏好是先给结论，再拆逻辑。")
    doc.save(str(docx_path))

    pdf_path = materials / "decision.pdf"
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "如果风险高，先止损，再升级处理。")
    page2 = pdf.new_page()
    page2.insert_text((72, 72), "我的决策方式是先看前提，再看证据，再给建议。")
    pdf.save(str(pdf_path))
    pdf.close()

    (materials / "style.png").write_bytes(_tiny_png_bytes())
    return materials


def test_owner_command_requires_primary_private(monkeypatch, tmp_path):
    _patch_bootstrap_paths(monkeypatch, tmp_path)

    resp = _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="guest",
            chat_id="chat",
            content="/owner-import start",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    assert "主用户私聊" in resp["text"]


def test_owner_import_build_apply_and_provider(monkeypatch, tmp_path):
    _patch_bootstrap_paths(monkeypatch, tmp_path)
    materials = _create_materials(tmp_path)

    resp = _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="/owner-import start",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    assert "已创建主用户导入任务" in resp["text"]

    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="如果信息逻辑不成立，我会先拆前提，再给建议。",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="不像我的是空泛安慰，像我的是先说结论再拆逻辑。",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content=f'/owner-import add-path "{materials}"',
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )

    build_resp = _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="/owner-import build",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    assert "主用户认知蒸馏已完成" in build_resp["text"]
    assert "可应用: 是" in build_resp["text"]

    apply_resp = _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="/owner-import apply",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    assert "主用户认知底座已生效" in apply_resp["text"]
    assert ob_compile.OWNER_SEED_PATH.exists()
    assert ob_compile.OWNER_PUBLIC_PATH.exists()
    assert ob_compile.LATEST_PROFILE_PATH.exists()
    assert reinforcement.OWNER_KNOWLEDGE_SUMMARY_PATH.exists()
    assert reinforcement.SKILL_REINFORCEMENT_PATH.exists()
    assert knowledge.KNOWLEDGE_CHUNKS_PATH.exists()
    assert knowledge.KNOWLEDGE_GRAPH_PATH.exists()

    profile_data = json.loads(ob_compile.LATEST_PROFILE_PATH.read_text(encoding="utf-8"))
    assert profile_data["reasoning_patterns"]
    assert profile_data["decision_policies"]

    owner_provider = OwnerCognitionProvider()
    owner_ctx = ChatContext(user_message="hi", sender_id="owner", chat_id="chat", msg_type="text")
    guest_ctx = ChatContext(user_message="hi", sender_id="guest", chat_id="chat", msg_type="text")
    owner_prompt = _run(owner_provider.provide(owner_ctx))
    guest_prompt = _run(owner_provider.provide(guest_ctx))
    assert owner_prompt is not None and "主用户认知底座" in owner_prompt
    assert guest_prompt is not None and "主用户通用方法论" in guest_prompt
    assert "主用户专业知识库" in owner_prompt

    reinforcement_data = json.loads(reinforcement.SKILL_REINFORCEMENT_PATH.read_text(encoding="utf-8"))
    assert reinforcement_data["skills"]
    owner_skill_names = list(reinforcement_data["skills"].keys())
    assert all((config.SKILLS_DIR / name / "SKILL.md").exists() for name in owner_skill_names)

    retrieval_provider = knowledge_provider.OwnerKnowledgeProvider()
    knowledge_ctx = ChatContext(
        user_message="小红书运营怎么做数据复盘和选题？",
        sender_id="owner",
        chat_id="chat",
        msg_type="text",
    )
    knowledge_prompt = _run(retrieval_provider.provide(knowledge_ctx))
    assert knowledge_prompt is not None and "知识命中" in knowledge_prompt
    assert "小红书运营" in knowledge_prompt or "数据复盘" in knowledge_prompt

    unrelated_ctx = ChatContext(
        user_message="量子引力和黑洞蒸发的数学证明是什么？",
        sender_id="owner",
        chat_id="chat",
        msg_type="text",
    )
    unrelated_prompt = _run(retrieval_provider.provide(unrelated_ctx))
    assert unrelated_prompt is None


def test_owner_correct_updates_latest_profile(monkeypatch, tmp_path):
    _patch_bootstrap_paths(monkeypatch, tmp_path)
    materials = _create_materials(tmp_path)

    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="/owner-import start",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="如果信息逻辑不成立，我会先拆前提，再给建议。",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content=f'/owner-import add-path "{materials}"',
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="/owner-import apply",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )

    resp = _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="/owner-correct 不像我的是空泛安慰，像我的是先说结论再拆逻辑。",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    assert "局部重编译" in resp["text"]

    profile_data = json.loads(ob_compile.LATEST_PROFILE_PATH.read_text(encoding="utf-8"))
    serialized = json.dumps(profile_data, ensure_ascii=False)
    assert "先说结论再拆逻辑" in serialized


def test_owner_skill_activation_updates_reinforcement(monkeypatch, tmp_path):
    _patch_bootstrap_paths(monkeypatch, tmp_path)
    materials = _create_materials(tmp_path)

    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="/owner-import start",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="如果信息逻辑不成立，我会先拆前提，再给建议。",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="遇到高风险问题时，我会先止损，再升级处理，再决定输出建议。",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="不像我的是空泛安慰，像我的是先说结论再拆逻辑。",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content=f'/owner-import add-path "{materials}"',
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )
    _run(
        commands.maybe_handle_owner_bootstrap_interaction(
            sender_id="owner",
            chat_id="chat",
            content="/owner-import apply",
            chat_type="p2p",
            msg_type="text",
            images=[],
        )
    )

    reinforcement_data = json.loads(reinforcement.SKILL_REINFORCEMENT_PATH.read_text(encoding="utf-8"))
    skill_name = next(iter(reinforcement_data["skills"]))

    deps = soul_agent.SoulDeps(sender_id="owner", chat_id="chat", chat_type="p2p")
    ctx = type("FakeRunContext", (), {"deps": deps})()
    result = _run(soul_agent._activate_skill_tool(ctx, skill_name))
    assert "技能已激活" in result

    updated = json.loads(reinforcement.SKILL_REINFORCEMENT_PATH.read_text(encoding="utf-8"))
    assert updated["skills"][skill_name]["usage_count"] == 1
    assert updated["skills"][skill_name]["stage"] in {"practice", "reinforced", "mastered"}

    knowledge_docs = sorted((tmp_path / "memory" / "owner_bootstrap" / "knowledge").glob("*.md"))
    assert knowledge_docs
    knowledge_text = knowledge_docs[0].read_text(encoding="utf-8")
    assert "mastery=" in knowledge_text
