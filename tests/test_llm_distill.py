"""蒸馏管线 LLM 增强测试。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from src.owner_bootstrap import llm_utils
from src.owner_bootstrap import atomize as ob_atomize
from src.owner_bootstrap import synthesize as ob_synthesize
from src.owner_bootstrap import score as ob_score
from src.owner_bootstrap.models import (
    CognitiveRule,
    ImportArtifact,
)


def _run(coro):
    return asyncio.run(coro)


# --------------- fixtures ---------------


def _make_artifact(text: str = "测试文本", source_type: str = "text") -> ImportArtifact:
    return ImportArtifact(
        artifact_id=f"artifact_{uuid.uuid4().hex[:6]}",
        source_type=source_type,
        label="test",
        text=text,
        media_type="text",
        privacy="private",
        created_at=datetime.now().isoformat(timespec="seconds"),
    )


def _make_llm_response(content: str):
    """构造 AsyncOpenAI 风格的 chat.completions.create 返回值。"""
    choice = SimpleNamespace(message=SimpleNamespace(content=content))
    return SimpleNamespace(choices=[choice])


def _make_mock_client(responses: list[str]):
    """构造一个 mock client，依次返回 responses 中的内容。"""
    client = MagicMock()
    side_effects = [_make_llm_response(r) for r in responses]
    client.chat.completions.create = AsyncMock(side_effect=side_effects)
    return client


# --------------- test_call_json_llm ---------------


def test_call_json_llm_disabled(monkeypatch):
    """USE_LLM=False 时直接返回 None，不调用任何模型。"""
    monkeypatch.setattr(llm_utils, "USE_LLM", False)
    result = _run(llm_utils.call_json_llm("system", "user"))
    assert result is None


def test_call_json_llm_success(monkeypatch):
    """主模型返回有效 JSON 时直接解析返回。"""
    monkeypatch.setattr(llm_utils, "USE_LLM", True)
    mock_client = _make_mock_client(['[{"dimension":"value_hierarchy","text":"原则一"}]'])

    with patch("src.config.get_async_llm_client", return_value=mock_client):
        with patch("src.config.llm_config") as mock_config:
            mock_config.json_model = "test-model"
            mock_config.json_fallback_chain = ["fallback-1", "fallback-2"]
            result = _run(llm_utils.call_json_llm("提取认知", "我的原则是先看前提"))

    assert isinstance(result, list)
    assert len(result) == 1
    assert result[0]["dimension"] == "value_hierarchy"


def test_call_json_llm_fallback(monkeypatch):
    """主模型抛异常时 fallback 到第二个模型。"""
    monkeypatch.setattr(llm_utils, "USE_LLM", True)

    call_count = {"n": 0}

    def mock_get_client(model):
        call_count["n"] += 1
        if call_count["n"] == 1:
            # 第一次调用（主模型）失败
            client = MagicMock()
            client.chat.completions.create = AsyncMock(side_effect=RuntimeError("rate limit"))
            return client
        # 第二次调用（fallback 模型）成功
        return _make_mock_client(['{"result": "ok"}'])

    with patch("src.config.get_async_llm_client", side_effect=mock_get_client):
        with patch("src.config.llm_config") as mock_config:
            mock_config.json_model = "main-model"
            mock_config.json_fallback_chain = ["fallback-1", "fallback-2"]
            result = _run(llm_utils.call_json_llm("system", "user"))

    assert result == {"result": "ok"}
    assert call_count["n"] == 2


def test_call_text_llm_disabled(monkeypatch):
    """USE_LLM=False 时直接返回 None。"""
    monkeypatch.setattr(llm_utils, "USE_LLM", False)
    result = _run(llm_utils.call_text_llm("system", "user"))
    assert result is None


def test_call_text_llm_success(monkeypatch):
    """主模型返回文本时直接返回。"""
    monkeypatch.setattr(llm_utils, "USE_LLM", True)
    mock_client = _make_mock_client(["综合认知规则：先判断逻辑再决定共情"])

    with patch("src.config.get_async_llm_client", return_value=mock_client):
        with patch("src.config.llm_config") as mock_config:
            mock_config.json_model = "test-model"
            mock_config.json_fallback_chain = ["fallback-1"]
            result = _run(llm_utils.call_text_llm("裁决冲突", "自述: X\n行为: Y"))

    assert "认知规则" in result


# --------------- test_atomize ---------------


def test_atomize_uses_shared_llm(monkeypatch):
    """atomize 的 _extract_via_llm 走共享 call_json_llm。"""
    monkeypatch.setattr(ob_atomize, "USE_LLM", True)
    artifact = _make_artifact("我的原则是先判断逻辑，再决定共情")

    mock_return = [
        {"dimension": "reasoning_patterns", "stance": "declared_self", "text": "先判断逻辑再共情", "confidence": 0.9}
    ]

    with patch("src.owner_bootstrap.atomize.call_json_llm", new_callable=AsyncMock, return_value=mock_return):
        units = _run(ob_atomize._extract_via_llm(artifact))

    assert len(units) == 1
    assert units[0].dimension == "reasoning_patterns"
    assert units[0].metadata.get("extracted_by") == "llm"


def test_atomize_fallback_when_llm_disabled(monkeypatch):
    """USE_LLM=False 时 _extract_via_llm 返回空，交给启发式。"""
    monkeypatch.setattr(ob_atomize, "USE_LLM", False)
    artifact = _make_artifact("我的原则是先看前提")
    units = _run(ob_atomize._extract_via_llm(artifact))
    assert units == []


# --------------- test_synthesize ---------------


def test_synthesize_llm_conflict_resolution(monkeypatch):
    """冲突裁决走 LLM 合并而非直接取 declared[0]。"""
    monkeypatch.setattr(ob_synthesize, "USE_LLM", True)

    async def mock_call_text(system_prompt, user_content, **kwargs):
        return "先判断逻辑再共情，但在紧急情绪场景会优先共情"

    with patch("src.owner_bootstrap.synthesize.call_text_llm", side_effect=mock_call_text):
        resolved, extra = _run(ob_synthesize._resolved_text(
            ["先判断逻辑再共情"],
            ["紧急情绪场景优先共情"],
        ))

    assert "先判断逻辑" in resolved
    assert "优先共情" in resolved
    assert extra.get("resolved_by") == "llm"


def test_synthesize_fallback_when_llm_fails(monkeypatch):
    """LLM 调用返回 None 时回退取 declared[0]。"""
    monkeypatch.setattr(ob_synthesize, "USE_LLM", True)

    async def mock_call_text(system_prompt, user_content, **kwargs):
        return None

    with patch("src.owner_bootstrap.synthesize.call_text_llm", side_effect=mock_call_text):
        resolved, extra = _run(ob_synthesize._resolved_text(
            ["先判断逻辑再共情"],
            ["紧急情绪场景优先共情"],
        ))

    assert resolved == "先判断逻辑再共情"
    assert "conflict_note" in extra
    assert "resolved_by" not in extra


# --------------- test_score ---------------


def test_score_llm_semantic_match(monkeypatch):
    """LLM 语义验证替代关键词匹配。"""
    monkeypatch.setattr(ob_score, "USE_LLM", True)

    items = [
        CognitiveRule(
            rule_id="r1", dimension="reasoning_patterns", summary="先看前提",
            declared_self=[], observed_pattern=[], resolved_rule="先看前提再下判断",
            confidence=0.85, priority=0.9, evidence=[],
        ),
        CognitiveRule(
            rule_id="r2", dimension="value_hierarchy", summary="忠于逻辑",
            declared_self=[], observed_pattern=[], resolved_rule="忠于逻辑而非情绪",
            confidence=0.88, priority=0.9, evidence=[],
        ),
    ]
    artifacts = [
        _make_artifact("上次那个问题我先拆了前提，然后一步步推出来的"),
        _make_artifact("他情绪很激动但我还是先分析了逻辑"),
    ]

    mock_return = [
        {"rule_index": 0, "matched": True, "confidence": 0.9},
        {"rule_index": 1, "matched": True, "confidence": 0.85},
    ]

    with patch("src.owner_bootstrap.score.call_json_llm", new_callable=AsyncMock, return_value=mock_return):
        score = _run(ob_score._llm_semantic_match(items, artifacts))

    assert score == 1.0  # 2/2 matched


def test_score_fallback_when_llm_returns_none(monkeypatch):
    """LLM 返回 None 时回退关键词匹配。"""
    monkeypatch.setattr(ob_score, "USE_LLM", True)

    items = [
        CognitiveRule(
            rule_id="r1", dimension="reasoning_patterns", summary="测试",
            declared_self=[], observed_pattern=[], resolved_rule="先看前提再下判断",
            confidence=0.85, priority=0.9, evidence=[],
        ),
    ]
    artifacts = [_make_artifact("先看前提再下判断")]

    with patch("src.owner_bootstrap.score.call_json_llm", new_callable=AsyncMock, return_value=None):
        score = _run(ob_score._llm_semantic_match(items, artifacts))

    # 回退关键词匹配，应该有命中
    assert score > 0
