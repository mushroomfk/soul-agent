"""
Wiki Lint — 知识健康检查引擎
受 Karpathy Wiki Health Check 启发，周级别运行。
检测知识库中的：矛盾、过时信息、孤岛（无引用支撑的声明）、缺失关联。
输出健康报告到 memory/reflections/lint_YYYY-MM-DD.md。
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from src.config import (
    MEMORY_DIR, AI_GENERATED_DIR, SOUL_DIR,
    llm_config, get_async_llm_client, memory_config,
)
from src.utils.frontmatter import build_frontmatter, parse_frontmatter
from src.utils.logger import logger
from src.utils.safe_io import safe_write_text
from src.utils.rate_limit import retry_with_backoff

# Lint 报告输出目录
LINT_OUTPUT_DIR = MEMORY_DIR / "reflections"

# 信息过时阈值（天）
STALE_THRESHOLD_DAYS = 30

LINT_SYSTEM_PROMPT = """你是一位知识库健康审计师。你的任务是检查以下知识文档，发现问题并给出建议。

检查维度：
1. **矛盾检测**：不同文件中对同一主题的描述是否存在冲突。
2. **过时信息**：距今超过 30 天未更新的策略或特征是否仍然适用。
3. **孤岛检测**：personality.md 中的特质声明是否有对话记忆或反思佐证。
4. **缺失关联**：是否有被提及但没有专门记录的重要主题。
5. **一致性**：persona.md（冻结层）与 personality.md（AI 生成）是否矛盾。

输出格式（严格遵守）：
## 矛盾
- [严重程度: 高/中/低] 描述矛盾 → 建议修复方式

## 过时
- [文件: xxx] 内容摘要 → 建议：保留/更新/删除

## 孤岛
- [声明] "xxx" 缺乏支撑 → 建议：补充佐证/删除

## 缺失
- [主题] xxx → 建议：创建专门记录

## 一致性
- OK / 发现 N 处不一致

## 总评
知识库健康度：优/良/中/差
改进优先级列表（最多 3 项）"""


async def wiki_lint() -> str | None:
    """
    执行知识库健康检查。
    收集所有知识文件内容，交给 LLM 做全面审计。
    返回报告文本，同时写入文件。
    """
    logger.info("Wiki Lint 开始执行...")

    # 收集知识库快照
    snapshot = _collect_knowledge_snapshot()
    if not snapshot or len(snapshot) < 200:
        logger.info("知识库内容太少，跳过 lint")
        return None

    # 调用 LLM 执行审计
    try:
        client = get_async_llm_client(llm_config.aux_model)
        response = await retry_with_backoff(
            client.chat.completions.create,
            model=llm_config.aux_model,
            messages=[
                {"role": "system", "content": LINT_SYSTEM_PROMPT},
                {"role": "user", "content": snapshot},
            ],
            max_tokens=2000,
            temperature=0.3,
        )
        report = response.choices[0].message.content.strip()
    except Exception as e:
        logger.error(f"Wiki Lint LLM 调用失败: {e}")
        return None

    if not report or len(report) < 50:
        logger.warning("Wiki Lint LLM 返回内容过短")
        return None

    # 保存报告
    today = date.today().isoformat()
    header = build_frontmatter(
        doc_type="lint",
        generator="wiki_lint",
        confidence=0.7,
    )
    full_report = header + f"# 知识库健康检查 — {today}\n\n{report}\n"

    LINT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_path = LINT_OUTPUT_DIR / f"lint_{today}.md"
    safe_write_text(output_path, full_report)
    logger.info(f"Wiki Lint 报告已保存: {output_path}")

    return report


def _collect_knowledge_snapshot() -> str:
    """
    收集知识库中所有关键文件的内容，拼成一个快照供 LLM 审查。
    控制总长度在 8000 字以内。
    """
    parts: list[str] = []
    budget = 8000
    used = 0

    # 1. persona.md（冻结层）
    persona_path = SOUL_DIR / "persona.md"
    if persona_path.exists():
        text = persona_path.read_text(encoding="utf-8").strip()
        section = f"### persona.md（冻结层，人类写的）\n{text}"
        parts.append(section)
        used += len(section)

    # 2. personality.md（AI 生成）
    personality_path = AI_GENERATED_DIR / "personality.md"
    if personality_path.exists():
        from src.utils.frontmatter import strip_frontmatter
        text = strip_frontmatter(personality_path.read_text(encoding="utf-8")).strip()
        meta = parse_frontmatter(personality_path.read_text(encoding="utf-8"))
        updated = meta.get("updated", "未知")
        section = f"### personality.md（AI 生成，最后更新 {updated}）\n{text}"
        parts.append(section)
        used += len(section)

    # 3. strategies.md
    strategies_path = memory_config.strategies_file
    if strategies_path.exists():
        text = strategies_path.read_text(encoding="utf-8").strip()
        # 截取到预算内
        remaining = budget - used - 500
        if len(text) > remaining:
            text = text[:remaining] + "\n…（已截取）"
        section = f"### strategies.md（运营策略库）\n{text}"
        parts.append(section)
        used += len(section)

    # 4. 最近反思（最多 3 篇）
    reflect_dir = MEMORY_DIR / "reflections"
    if reflect_dir.exists():
        recent_files = sorted(reflect_dir.glob("*.md"), reverse=True)[:3]
        for f in recent_files:
            if f.name.startswith("lint_"):
                continue
            text = f.read_text(encoding="utf-8").strip()
            remaining = budget - used - 200
            if remaining < 200:
                break
            if len(text) > remaining:
                text = text[:remaining] + "\n…（已截取）"
            section = f"### {f.name}（反思）\n{text}"
            parts.append(section)
            used += len(section)

    # 5. 过时检测线索：列出各文件的 frontmatter 日期
    stale_info = _detect_stale_files()
    if stale_info:
        parts.append(f"### 文件时效信息\n{stale_info}")

    return "\n\n---\n\n".join(parts)


def _detect_stale_files() -> str:
    """检测超过 STALE_THRESHOLD_DAYS 未更新的 AI 生成文件"""
    stale_lines: list[str] = []
    threshold = date.today() - timedelta(days=STALE_THRESHOLD_DAYS)

    # 检查 personality.md
    personality = AI_GENERATED_DIR / "personality.md"
    if personality.exists():
        meta = parse_frontmatter(personality.read_text(encoding="utf-8"))
        updated = meta.get("date", "")
        if updated and updated < threshold.isoformat():
            stale_lines.append(f"- personality.md 最后更新 {updated}（超 {STALE_THRESHOLD_DAYS} 天）")

    # 检查策略库中的日期标签
    strategies = memory_config.strategies_file
    if strategies.exists():
        text = strategies.read_text(encoding="utf-8")
        # 找最旧的日期标签
        dates = re.findall(r"\[(\d{4}-\d{2}-\d{2})\]", text)
        if dates:
            oldest = min(dates)
            if oldest < threshold.isoformat():
                stale_lines.append(f"- strategies.md 含 {oldest} 以来的条目（最旧已超 {STALE_THRESHOLD_DAYS} 天）")

    # 检查 HEARTBEAT.md
    heartbeat = AI_GENERATED_DIR / "HEARTBEAT.md"
    if heartbeat.exists():
        text = heartbeat.read_text(encoding="utf-8")
        m = re.search(r"Last check:\s*([\d-]+)", text)
        if m and m.group(1) < threshold.isoformat():
            stale_lines.append(f"- HEARTBEAT.md 最后检查 {m.group(1)}（超 {STALE_THRESHOLD_DAYS} 天）")

    return "\n".join(stale_lines)
