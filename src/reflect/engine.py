"""
反思引擎
灵感来源：Hindsight 的 daily/weekly/monthly reflection
通过 LLM 分析近期对话，提取洞察写入策略库（程序记忆）和情感记忆。
"""

from __future__ import annotations

from datetime import date, timedelta

from src.config import llm_config, memory_config, list_user_ids
from src.memory.episodic import get_recent_notes
from src.memory.dreaming import get_recent_dream_summary
from src.memory.procedural import read_strategies, update_strategy
from src.memory.emotional import read_profile, update_profile
from src.growth.stage import get_current_stage_label
from src.utils.logger import logger


async def _call_llm(system: str, user: str) -> str:
    """调用 LLM（用 mem0_model，便宜且中文好）"""
    try:
        from src.config import get_async_llm_client
        client = get_async_llm_client(llm_config.mem0_model)
        response = await client.chat.completions.create(
            model=llm_config.mem0_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.7,
            max_tokens=1500,
        )
        return response.choices[0].message.content or ""
    except Exception as e:
        logger.error(f"反思引擎 LLM 调用失败: {e}")
        return ""


# ──────────────────────────────────────────────
# 日反思：每天结束时运行
# ──────────────────────────────────────────────

DAILY_REFLECT_SYSTEM = """你是一位小红书运营分析师，负责复盘今日的运营对话记录。
请基于今天的对话摘要，提取 3-5 条关键洞察。

输出格式（严格遵守）：
## 今日洞察

- 洞察1
- 洞察2
- 洞察3

## 策略建议

- 建议1（可复用的运营策略）
- 建议2

## 用户状态变化

（用一句话描述用户今天的情绪/进展/变化，如无明显变化可写"无明显变化"）

## 短期目标建议

- 目标1（一句话，本周可执行）
- 目标2
（0-3 条，基于今日对话与用户状态；若无明确目标可写"暂无"）
"""


async def daily_reflect(user_id: str | None = None) -> str | None:
    """
    日反思：分析今日对话，提取洞察和策略建议。
    user_id 不为空时读取该用户的数据，用户状态写入 per-user，策略写入全局。
    返回反思结果文本。
    """
    notes = get_recent_notes(days=1, user_id=user_id)
    if not notes:
        logger.info(f"日反思：今日无对话记录，跳过 (user={user_id})")
        return None

    today_date, today_content = notes[0]
    if not today_content.strip():
        logger.info(f"日反思：今日对话为空，跳过 (user={user_id})")
        return None

    # 收集上下文
    stage_label = get_current_stage_label()
    profile = read_profile(user_id=user_id)
    dream_summary = get_recent_dream_summary(user_id or "", days=3, max_chars=900) if user_id else ""

    # 获取近期活跃规律摘要（时间线数据）
    from src.memory.timeline import get_activity_summary
    activity = get_activity_summary(days=1)

    user_prompt = (
        f"今天日期: {today_date.isoformat()}\n"
        f"用户当前成长阶段: {stage_label}\n\n"
        f"--- 用户画像 ---\n{profile[:1500] if profile else '暂无'}\n\n"
        + (f"--- 最近夜间梦境线索 ---\n{dream_summary}\n\n" if dream_summary else "")
        + (f"--- 今日活跃规律 ---\n{activity}\n\n" if activity else "")
        + f"--- 今日对话摘要 ---\n{today_content}"
    )

    result = await _call_llm(DAILY_REFLECT_SYSTEM, user_prompt)
    if not result:
        return None

    logger.info(f"日反思完成 (user={user_id})，结果长度: {len(result)}")

    # 策略建议 → 全局程序记忆
    _extract_and_save_strategies(result, today_date)

    # 用户状态变化 → 该用户的情感记忆
    _extract_and_save_user_state(result, today_date, user_id=user_id)

    # 保存反思笔记（带用户标识，避免多用户覆盖）
    _save_reflection_note(result, today_date, "daily", user_id=user_id)

    # 预生成当天日摘要缓存（从反思结果提取核心段落，后续读取零延迟）
    try:
        from src.memory.episodic import save_digest
        save_digest(today_date, result, user_id=user_id)
    except Exception as e:
        logger.warning(f"日摘要预生成失败: {e}")

    return result


async def daily_reflect_all_users() -> None:
    """
    遍历所有用户执行日反思，最后统一做全局操作（目标提取 + 情绪权重微调）。
    目标提取从所有用户的反思结果中合并提取，避免跨用户覆盖。
    由定时调度器调用。
    """
    user_ids = list_user_ids()
    if not user_ids:
        # 兼容：无用户目录时走旧逻辑（含目标提取）
        result = await daily_reflect()
        if result:
            _extract_and_save_goals_daily(result)
        await _daily_soul_weight_update()
        return

    # 收集所有用户的反思结果，每个用户独立提取目标
    all_results: list[str] = []
    for uid in user_ids:
        try:
            result = await daily_reflect(user_id=uid)
            if result:
                all_results.append(result)
                # 每个用户从自己的反思中独立提取目标（per-user goals.json）
                _extract_and_save_goals_daily_per_user(result, uid)
        except Exception as e:
            logger.error(f"日反思异常 (user={uid}): {e}")

    # 全局操作 2：情绪权重微调（一天一次，不分用户）
    await _daily_soul_weight_update()

    # 全局操作 3：Evolver 进化引擎每日任务
    try:
        from src.evolve.engine import evolve_daily
        await evolve_daily()
    except Exception as e:
        logger.warning(f"每日进化任务异常（不影响反思主流程）: {e}")

    # 全局操作 4：重建知识索引（Wiki Index）
    try:
        from src.memory.wiki_index import rebuild_index
        rebuild_index()
    except Exception as e:
        logger.warning(f"知识索引重建异常: {e}")


# ──────────────────────────────────────────────
# 周反思：每周日运行
# ──────────────────────────────────────────────

WEEKLY_REFLECT_SYSTEM = """你是一位小红书运营战略顾问，负责做本周运营复盘。
请基于本周的每日反思和对话记录，生成一份周度复盘报告。

输出格式（严格遵守）：
## 本周总结

（2-3 句话概括本周运营情况）

## 成功经验

- 经验1（什么做法有效，为什么有效）
- 经验2

## 待改进

- 问题1（什么做法效果不好，建议怎么调整）

## 下周建议

- 建议1（具体可执行的行动项）
- 建议2

## 下周目标

- 目标1（一句话）
- 目标2
（0-3 条短期目标，用于更新目标系统；若无可写"暂无"）

## 策略更新

（如果发现了新的有效策略模式，用一句话概括。如无新发现写"暂无"）
"""


async def weekly_reflect(user_id: str | None = None) -> str | None:
    """
    周反思：分析本周对话和日反思，生成周度复盘。
    user_id 不为空时读取该用户的数据。
    """
    notes = get_recent_notes(days=7, user_id=user_id)
    if not notes:
        logger.info(f"周反思：本周无对话记录，跳过 (user={user_id})")
        return None

    weekly_reflections = _load_weekly_reflections(user_id=user_id)

    stage_label = get_current_stage_label()
    strategies = read_strategies()
    dream_summary = get_recent_dream_summary(user_id or "", days=7, max_chars=1200) if user_id else ""

    notes_text = ""
    for d, content in notes:
        if content.strip():
            notes_text += f"\n### {d.isoformat()}\n{content}\n"

    from src.memory.timeline import get_activity_summary
    activity = get_activity_summary(days=7)

    user_prompt = (
        f"本周日期范围: {(date.today() - timedelta(days=6)).isoformat()} ~ {date.today().isoformat()}\n"
        f"用户当前成长阶段: {stage_label}\n\n"
        + (f"--- 本周活跃规律 ---\n{activity}\n\n" if activity else "")
        + (f"--- 最近夜间梦境线索 ---\n{dream_summary}\n\n" if dream_summary else "")
        + f"--- 现有策略库 ---\n{strategies[:2000] if strategies else '暂无'}\n\n"
        f"--- 本周日反思 ---\n{weekly_reflections[:4000] if weekly_reflections else '暂无'}\n\n"
        f"--- 本周对话摘要 ---\n{notes_text[:6000]}"
    )

    result = await _call_llm(WEEKLY_REFLECT_SYSTEM, user_prompt)
    if not result:
        return None

    logger.info(f"周反思完成 (user={user_id})，结果长度: {len(result)}")

    # 策略更新 → 全局程序记忆
    _extract_and_save_weekly_strategies(result)

    # 保存周反思笔记（带用户标识）
    _save_reflection_note(result, date.today(), "weekly", user_id=user_id)

    return result


async def weekly_reflect_all_users() -> None:
    """
    遍历所有用户执行周反思，最后统一做全局操作（目标提取 + personality 精简 + 灵魂审视）。
    由定时调度器调用。
    """
    user_ids = list_user_ids()
    all_results: list[str] = []

    if not user_ids:
        result = await weekly_reflect()
        if result:
            all_results.append(result)
    else:
        for uid in user_ids:
            try:
                result = await weekly_reflect(user_id=uid)
                if result:
                    all_results.append(result)
                    # 每个用户独立提取下周目标（per-user goals.json）
                    _extract_and_save_goals_weekly_per_user(result, uid)
            except Exception as e:
                logger.error(f"周反思异常 (user={uid}): {e}")

    # 全局操作 2：personality 精简 + 灵魂结构审视（一周一次）
    await _weekly_personality_review()
    await _weekly_soul_review()

    # 全局操作 3：Evolver 进化引擎每周任务
    try:
        from src.evolve.engine import evolve_weekly
        await evolve_weekly()
    except Exception as e:
        logger.warning(f"每周进化任务异常（不影响反思主流程）: {e}")

    # 全局操作 4：知识库健康检查（Wiki Lint，仅周反思触发）
    try:
        from src.reflect.lint import wiki_lint
        await wiki_lint()
    except Exception as e:
        logger.warning(f"Wiki Lint 异常: {e}")

    # 全局操作 5：重建知识索引（Wiki Index）
    try:
        from src.memory.wiki_index import rebuild_index
        rebuild_index()
    except Exception as e:
        logger.warning(f"知识索引重建异常: {e}")


# ──────────────────────────────────────────────
# 辅助函数：解析反思结果并写入记忆
# ──────────────────────────────────────────────

def _extract_and_save_strategies(reflection: str, d: date) -> None:
    """从日反思中提取策略建议，追加到程序记忆"""
    # 提取「策略建议」section
    import re
    match = re.search(r"##\s*策略建议\s*\n([\s\S]*?)(?=\n##|\Z)", reflection)
    if not match:
        return
    suggestions = match.group(1).strip()
    if not suggestions or suggestions == "(暂无)" or len(suggestions) < 5:
        return

    # 追加到策略库的「日反思洞察」section
    current = _read_strategy_section("日反思洞察")
    entry = f"\n### {d.isoformat()}\n{suggestions}"
    new_content = (current + entry) if current else entry.strip()

    # 保留最近 60 天的洞察，避免无限增长
    new_content = _trim_dated_sections(new_content, keep_days=60)
    update_strategy("日反思洞察", new_content)
    logger.debug(f"策略建议已写入程序记忆: {d.isoformat()}")


def _extract_goal_bullets(reflection: str, section_name: str) -> list[str]:
    """从反思文本中提取指定 section 下的 bullet 列表"""
    import re
    match = re.search(rf"##\s*{section_name}\s*\n([\s\S]*?)(?=\n##|\Z)", reflection)
    if not match:
        return []
    block = match.group(1).strip()
    if not block or "暂无" in block:
        return []
    goals = []
    for line in block.splitlines():
        line = line.strip()
        if line.startswith("- ") or line.startswith("* "):
            content = line[2:].strip()
            if content and len(content) > 2:
                goals.append(content)
    return goals[:5]


def _extract_and_save_goals_daily(reflection: str) -> None:
    """从日反思中提取短期目标建议，合并到目标系统（先清理过期目标）"""
    from src.mind.goals import set_goals_from_reflection, _expire_stale_goals
    from src.mind.state import get_goals
    from datetime import datetime

    current = get_goals()
    short = list(current.get("short_term", []))

    # 先清理过期目标：已完成/已放弃的不保留
    _expire_stale_goals({"short_term": short})
    short = [g for g in short if isinstance(g, dict) and g.get("progress") in ("未开始", "进行中")]

    new_contents = _extract_goal_bullets(reflection, "短期目标建议")
    if not new_contents and not short:
        return  # 没有新目标也没有活跃旧目标

    if new_contents:
        # 保留最近 2 条活跃目标，追加新目标（最多 3 条），总长不超过 5
        short = short[-2:]
        for c in new_contents[:3]:
            short.append({
                "content": c,
                "progress": "进行中",
                "created_at": datetime.now().isoformat(),
            })
    short = short[-5:]
    set_goals_from_reflection(short_term=short)
    logger.info(f"日反思已更新短期目标: 活跃 {len(short)} 条, 新增 {len(new_contents)} 条")


def _extract_and_save_goals_weekly(reflection: str) -> None:
    """从周反思中提取下周目标，更新短期目标列表"""
    from src.mind.goals import set_goals_from_reflection
    from datetime import datetime

    new_contents = _extract_goal_bullets(reflection, "下周目标")
    if not new_contents:
        return
    short = [
        {"content": c, "progress": "未开始", "created_at": datetime.now().isoformat()}
        for c in new_contents[:5]
    ]
    set_goals_from_reflection(short_term=short)
    logger.debug(f"周反思已更新下周目标: {len(short)} 条")


def _extract_and_save_goals_daily_per_user(reflection: str, user_id: str) -> None:
    """从日反思中为指定用户独立提取短期目标（per-user goals.json）"""
    from src.mind.goals import (
        load_user_goals, save_user_goals, _expire_stale_goals, _ensure_goal_item,
    )
    goals = load_user_goals(user_id)
    short = list(goals.get("short_term", []))

    _expire_stale_goals({"short_term": short})
    short = [g for g in short if isinstance(g, dict) and g.get("progress") in ("未开始", "进行中")]

    new_contents = _extract_goal_bullets(reflection, "短期目标建议")
    if not new_contents and not short:
        return

    if new_contents:
        short = short[-2:]
        for c in new_contents[:3]:
            short.append(_ensure_goal_item({
                "content": c,
                "progress": "进行中",
            }))
    goals["short_term"] = short[-5:]
    save_user_goals(user_id, goals)
    logger.info(f"日反思已更新用户目标 (user={user_id[:12]}...): 活跃 {len(short)} 条, 新增 {len(new_contents)} 条")


def _extract_and_save_goals_weekly_per_user(reflection: str, user_id: str) -> None:
    """从周反思中为指定用户独立提取下周目标（per-user goals.json）"""
    from src.mind.goals import save_user_goals, load_user_goals, _ensure_goal_item

    new_contents = _extract_goal_bullets(reflection, "下周目标")
    if not new_contents:
        return
    goals = load_user_goals(user_id)
    goals["short_term"] = [
        _ensure_goal_item({"content": c, "progress": "未开始"})
        for c in new_contents[:5]
    ]
    save_user_goals(user_id, goals)
    logger.debug(f"周反思已更新用户下周目标 (user={user_id[:12]}...): {len(new_contents)} 条")


def _extract_and_save_user_state(reflection: str, d: date, *, user_id: str | None = None) -> None:
    """从日反思中提取用户状态变化，追加到该用户的情感记忆"""
    import re
    match = re.search(r"##\s*用户状态变化\s*\n([\s\S]*?)(?=\n##|\Z)", reflection)
    if not match:
        return
    state = match.group(1).strip()
    if not state or state == "无明显变化" or len(state) < 3:
        return

    from src.memory.emotional import _get_section
    current = _get_section("状态记录", user_id=user_id)
    entry = f"- {d.isoformat()} {state}"
    if current and "(暂无)" not in current:
        if entry.strip() in current:
            return
        lines = current.strip().splitlines()
        lines.append(entry)
        if len(lines) > 100:
            lines = lines[-100:]
        new_content = "\n".join(lines)
    else:
        new_content = entry

    update_profile("状态记录", new_content, user_id=user_id)
    logger.debug(f"用户状态已写入情感记忆 (user={user_id}): {state[:30]}...")


def _extract_and_save_weekly_strategies(reflection: str) -> None:
    """从周反思中提取策略更新，写入程序记忆"""
    import re

    # 提取成功经验
    match = re.search(r"##\s*成功经验\s*\n([\s\S]*?)(?=\n##|\Z)", reflection)
    if match:
        content = match.group(1).strip()
        if content and len(content) > 5:
            update_strategy("成功经验", content)

    # 提取策略更新
    match = re.search(r"##\s*策略更新\s*\n([\s\S]*?)(?=\n##|\Z)", reflection)
    if match:
        content = match.group(1).strip()
        if content and content != "暂无" and len(content) > 5:
            current = _read_strategy_section("周反思策略")
            today = date.today().isoformat()
            entry = f"\n### {today}\n{content}"
            new_content = (current + entry) if current else entry.strip()
            new_content = _trim_dated_sections(new_content, keep_days=180)
            update_strategy("周反思策略", new_content)


def _save_reflection_note(
    content: str, d: date, reflect_type: str, *, user_id: str | None = None
) -> None:
    """将反思结果保存为文件（含 frontmatter 元数据）"""
    reflect_dir = memory_config.daily_dir.parent / "reflections"
    reflect_dir.mkdir(parents=True, exist_ok=True)
    uid_part = f"_{user_id}" if user_id else ""
    filename = f"{d.isoformat()}{uid_part}_{reflect_type}.md"
    path = reflect_dir / filename

    # 注入 frontmatter：标注来源和类型，便于后续 lint 审计
    from src.utils.frontmatter import inject_frontmatter
    sources = []
    if user_id:
        sources.append(f"memory/users/{user_id}/daily/{d.isoformat()}.md")
    content_with_meta = inject_frontmatter(
        content,
        doc_type="reflection",
        generator="reflect_engine",
        sources=sources or None,
        extra={"reflect_type": reflect_type},
    )
    from src.utils.safe_io import safe_write_text
    safe_write_text(path, content_with_meta)
    logger.debug(f"反思笔记已保存: {path}")


def _load_weekly_reflections(*, user_id: str | None = None) -> str:
    """加载本周的日反思（指定用户或全部）"""
    reflect_dir = memory_config.daily_dir.parent / "reflections"
    if not reflect_dir.exists():
        return ""
    texts = []
    for i in range(7):
        d = date.today() - timedelta(days=i)
        # 优先加载带 user_id 的文件，兼容旧的不带 user_id 的文件
        if user_id:
            path = reflect_dir / f"{d.isoformat()}_{user_id}_daily.md"
        else:
            path = reflect_dir / f"{d.isoformat()}_daily.md"
        if path.exists():
            texts.append(f"### {d.isoformat()}\n{path.read_text(encoding='utf-8').strip()}")
    return "\n\n".join(texts)


def _read_strategy_section(section: str) -> str:
    """读取策略库中指定 section"""
    import re
    raw = read_strategies()
    if not raw:
        return ""
    parts = re.split(r"\n##\s+", raw, maxsplit=0)
    for i in range(1, len(parts)):
        block = parts[i]
        if "\n" in block:
            title, body = block.split("\n", 1)
        else:
            title, body = block.strip(), ""
        if title.strip() == section:
            return body.strip()
    return ""


# ──────────────────────────────────────────────
# 周度规则整理：审视并精简 personality.md
# ──────────────────────────────────────────────

PERSONALITY_REVIEW_SYSTEM = """你是 Bot 的自我审视意识，负责整理 personality.md 文件。

该文件有 6 个 section：说话风格、喜好与偏好、处事原则、运营规则、自定义提示、工具使用经验。
每个 section 下面是一些条目（以 - 开头）。

你的任务：
1. 删除重复/高度相似的条目（保留表达更好的那个）
2. 删除已过时、不再适用的条目
3. 合并可以归纳为一条的同类条目
4. 保持每个 section 最多 10 条

输出格式（严格遵守）：直接输出整理后的完整 markdown 文件内容。
- 保持原来的标题、引用头和 section 结构
- 如果某个 section 没有条目，保留"（暂无，等 Bot 自己发现）"
- 不要添加新条目，只做精简合并
- 不要输出任何额外说明文字，直接输出文件内容"""


async def _weekly_personality_review() -> None:
    """周度审视 personality.md，精简冗余条目"""
    from src.config import AI_GENERATED_DIR

    personality_path = AI_GENERATED_DIR / "personality.md"
    if not personality_path.exists():
        return

    raw = personality_path.read_text(encoding="utf-8").strip()
    if not raw or len(raw) < 100:
        return

    # 移除 frontmatter 再交给 LLM 整理（防止 LLM 把元数据当内容）
    from src.utils.frontmatter import strip_frontmatter
    raw = strip_frontmatter(raw).strip()

    # 条目太少不需要整理（少于 8 条 bullet）
    bullet_count = raw.count("\n- ")
    if bullet_count < 8:
        logger.debug(f"personality.md 条目较少({bullet_count})，跳过整理")
        return

    result = await _call_llm(PERSONALITY_REVIEW_SYSTEM, raw)
    if not result or len(result) < 50:
        logger.warning("周度规则整理 LLM 返回为空，跳过")
        return

    # 基本验证：整理后的内容应包含关键 section
    required_sections = ["## 说话风格", "## 处事原则", "## 运营规则", "## 自定义提示"]
    if not all(s in result for s in required_sections):
        logger.warning("周度规则整理结果格式不对，跳过写入")
        return

    # 确保不会比原来多（防止 LLM 编造新条目）
    new_bullet_count = result.count("\n- ")
    if new_bullet_count > bullet_count + 2:
        logger.warning(f"整理后条目({new_bullet_count})比原来({bullet_count})还多，跳过")
        return

    # 注入 frontmatter 标注生成来源
    from src.utils.frontmatter import inject_frontmatter
    result_with_meta = inject_frontmatter(
        result.strip() + "\n",
        doc_type="personality",
        generator="reflect_engine",
        extra={"review_type": "weekly_cleanup"},
    )
    try:
        from src.owner_bootstrap.compile import (
            is_owner_bootstrap_active,
            record_candidate_cognitive_update,
        )
        if is_owner_bootstrap_active():
            record_candidate_cognitive_update(
                source="reflect_personality_review",
                section="weekly_cleanup",
                content=result,
                metadata={"writer": "reflect.engine"},
            )
            logger.info("主用户底座已启用，周度 personality 整理写入候选区")
            return
    except Exception:
        pass
    from src.utils.safe_io import safe_write_text
    safe_write_text(personality_path, result_with_meta)
    logger.info(f"周度规则整理完成: {bullet_count} → {new_bullet_count} 条")
    from src.memory.timeline import log_evolve
    log_evolve("review", f"周度规则整理: {bullet_count}→{new_bullet_count} 条", "weekly_reflect")


def _trim_dated_sections(content: str, keep_days: int = 14) -> str:
    """
    清理带日期标题（### YYYY-MM-DD）的内容，只保留最近 N 天的。
    避免策略库无限增长。
    """
    import re
    cutoff = (date.today() - timedelta(days=keep_days)).isoformat()
    sections = re.split(r"(###\s+\d{4}-\d{2}-\d{2})", content)

    result_parts = []
    i = 0
    while i < len(sections):
        part = sections[i]
        match = re.match(r"###\s+(\d{4}-\d{2}-\d{2})", part)
        if match:
            section_date = match.group(1)
            # 该 section 的标题
            title = part
            # 该 section 的内容在下一个元素
            body = sections[i + 1] if i + 1 < len(sections) else ""
            if section_date >= cutoff:
                result_parts.append(title + body)
            i += 2
        else:
            # 非日期标题的内容，保留
            if part.strip():
                result_parts.append(part)
            i += 1

    return "\n".join(result_parts).strip()


# ──────────────────────────────────────────────
# 日反思：贝叶斯式更新情绪 base_weight
# ──────────────────────────────────────────────

# 学习率：每日微调幅度（小步慢走，防止剧烈波动）
_WEIGHT_LEARN_RATE = 0.03
# 衰减率：未被选中的情绪 base_weight 缓慢下降
_WEIGHT_DECAY_RATE = 0.01


async def _daily_soul_weight_update() -> None:
    """
    贝叶斯式微调情绪 base_weight。
    从今日 daily notes 判断是否有足够对话，然后根据当前活跃情绪微调权重：
    - 被触发的情绪权重微升（更容易出现 → 权重增长）
    - 未被触发的情绪权重微降（长期不出现 → 权重衰减）
    """
    from src.mind.soul_config import (
        load_soul_config, evolve_soul_config, WEIGHT_MIN, WEIGHT_MAX,
    )

    # 判断今日是否有足够对话：扫描所有用户
    has_notes = False
    for uid in list_user_ids():
        notes = get_recent_notes(days=1, user_id=uid)
        if notes and notes[0][1].strip():
            has_notes = True
            break
    if not has_notes:
        # 兼容：无用户目录时检查旧路径
        notes = get_recent_notes(days=1)
        if not notes or not notes[0][1].strip():
            logger.debug("今日无对话记录，跳过 base_weight 更新")
            return

    # 从主用户的 per-user 情绪获取活跃情绪（不受客人对话干扰）
    from src.mind.state import get_user_emotion
    from src.config import PRIMARY_SENDER_IDS
    active_emotions: set[str] = set()
    for pid in PRIMARY_SENDER_IDS:
        emotion = get_user_emotion(pid)
        active_emotions.add(emotion.get("primary", ""))
        active_emotions.add(emotion.get("secondary", ""))
    active_emotions.discard("")

    if not active_emotions:
        return

    config = load_soul_config()
    emotions = config.get("emotions", [])
    changed = False

    for e in emotions:
        old_w = e.get("base_weight", 0.5)
        if e["id"] in active_emotions:
            # 被触发：权重微升
            new_w = min(WEIGHT_MAX, old_w + _WEIGHT_LEARN_RATE)
        else:
            # 未被触发：权重微降
            new_w = max(WEIGHT_MIN, old_w - _WEIGHT_DECAY_RATE)

        if abs(new_w - old_w) > 0.001:
            e["base_weight"] = round(new_w, 3)
            changed = True

    if changed:
        config["emotions"] = emotions
        success = evolve_soul_config(config, trigger="日反思-情绪权重微调")
        if success:
            logger.info(f"情绪 base_weight 微调完成，活跃情绪: {active_emotions}")
    else:
        logger.debug("情绪 base_weight 无变化，跳过")


# ──────────────────────────────────────────────
# 周反思：灵魂结构审视
# ──────────────────────────────────────────────

SOUL_REVIEW_SYSTEM = """你是 Bot 的灵魂审视意识，负责审视和优化灵魂结构配置。

当前配置包含：
- emotions：情绪定义列表（每个有 id、label、desc、base_weight）
- modes：心理模式列表（每个有 id、label、behavior）
- inner_voice_style：内心独白思考风格

你的任务：
1. 审视情绪列表：
   - base_weight 长期低于 0.15 的情绪可以标记为淘汰
   - 如果发现 Bot在本周互动中经常出现某种未被定义的情绪倾向，可以建议新增（最多 1 个）
   - 新增情绪的 base_weight 必须在 0.3-0.6 之间
2. 审视模式列表：
   - 合并高度相似的模式
   - 如果某个模式的 behavior 描述可以更贴合 Bot当前阶段，可以微调
3. 审视 inner_voice_style：
   - 如果 Bot的思考方式有了新的特点，可以微调风格描述

约束（必须遵守）：
- 情绪数量保持 6-12 个，模式数量保持 4-8 个
- 不可删除 curious（好奇）和 calm（平静）情绪
- 不可删除 supportive（支持）和 focused（专注）模式
- 每次最多改动 1 个维度（情绪 或 模式 或 独白风格），不要全改
- 大部分周应该是"无需变更"——只在真正有意义时才改

输出严格为以下 JSON，不要其他文字：
{
  "need_change": true/false,
  "change_type": "emotion / mode / voice_style / none",
  "change_desc": "一句话描述改了什么",
  "updated_config": { ... 完整的新配置 JSON（包含 emotions, modes, inner_voice_style）... }
}

如果无需变更，输出：
{"need_change": false, "change_type": "none", "change_desc": "", "updated_config": null}"""


async def _call_soul_review_llm(system: str, user: str) -> str:
    """灵魂审视专用 LLM 调用（max_tokens 更高，需要输出完整配置 JSON）"""
    try:
        from src.config import get_async_llm_client
        client = get_async_llm_client(llm_config.mem0_model)
        response = await client.chat.completions.create(
            model=llm_config.mem0_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.5,
            max_tokens=3000,
        )
        return response.choices[0].message.content or ""
    except Exception as e:
        logger.error(f"灵魂审视 LLM 调用失败: {e}")
        return ""


async def _weekly_soul_review() -> None:
    """周度灵魂结构审视：LLM 审视 soul_config.json 并决定是否进化"""
    import json as _json
    import re as _re

    from src.mind.soul_config import load_soul_config, evolve_soul_config, validate_against_baselines
    from src.memory.timeline import get_activity_summary

    config = load_soul_config()

    # 组装上下文：当前配置 + 本周活跃规律
    activity = get_activity_summary(days=7)
    user_prompt = (
        f"--- 当前灵魂配置 ---\n{_json.dumps(config, ensure_ascii=False, indent=2)}\n\n"
        + (f"--- 本周活跃规律 ---\n{activity}\n\n" if activity else "")
        + "请审视上述配置，决定是否需要进化。"
    )

    # 灵魂审视需要输出完整配置 JSON，用更高 max_tokens
    result = await _call_soul_review_llm(SOUL_REVIEW_SYSTEM, user_prompt)
    if not result:
        logger.debug("周度灵魂审视 LLM 返回为空，跳过")
        return

    # 解析 JSON
    try:
        data = _json.loads(result)
    except _json.JSONDecodeError:
        m = _re.search(r"\{[\s\S]*\}", result)
        if m:
            try:
                data = _json.loads(m.group())
            except _json.JSONDecodeError:
                logger.warning("周度灵魂审视 JSON 解析失败，跳过")
                return
        else:
            logger.warning("周度灵魂审视无法提取 JSON，跳过")
            return

    need_change = data.get("need_change", False)
    if not need_change:
        logger.info("周度灵魂审视：无需变更")
        return

    change_type = data.get("change_type", "none")
    change_desc = data.get("change_desc", "")
    updated_config = data.get("updated_config")

    if not updated_config or not isinstance(updated_config, dict):
        logger.warning("周度灵魂审视：updated_config 无效，跳过")
        return

    # 保留 version 和 last_evolved（由 evolve_soul_config 管理）
    updated_config["version"] = config.get("version", 1)
    updated_config["last_evolved"] = config.get("last_evolved", "")

    # 底线校验
    valid, reason = validate_against_baselines(updated_config)
    if not valid:
        logger.warning(f"周度灵魂审视被拦截: {reason}")
        return

    # 限速校验：只允许改 1 个维度
    dims_changed = 0
    if _json.dumps(updated_config.get("emotions"), sort_keys=True) != _json.dumps(config.get("emotions"), sort_keys=True):
        dims_changed += 1
    if _json.dumps(updated_config.get("modes"), sort_keys=True) != _json.dumps(config.get("modes"), sort_keys=True):
        dims_changed += 1
    if updated_config.get("inner_voice_style") != config.get("inner_voice_style"):
        dims_changed += 1

    if dims_changed > 1:
        logger.warning(f"周度灵魂审视改了 {dims_changed} 个维度（限制 1 个），跳过")
        return

    if dims_changed == 0:
        logger.info("周度灵魂审视：实际无变化，跳过")
        return

    # 执行进化
    success = evolve_soul_config(updated_config, trigger=f"周反思-{change_type}: {change_desc[:50]}")
    if success:
        logger.info(f"周度灵魂结构进化: [{change_type}] {change_desc}")
