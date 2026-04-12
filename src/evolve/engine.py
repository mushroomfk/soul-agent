"""
Evolver 进化引擎 -- 编排器
融合信号感知、Gene 驱动自省、自生成、自适应频率、大胆变更、主动进化循环。

提供四个入口:
  - maybe_evolve_after_chat(ctx)  每轮 after_chat 钩子
  - evolve_daily()                每日反思末尾调用
  - evolve_weekly()               每周反思末尾调用
  - proactive_evolve()            每日 14:15 定时主动进化
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from src.config import llm_config, MEMORY_DIR, AI_GENERATED_DIR
from src.config import is_primary_sender_id, SOUL_DIR
from src.memory.timeline import log_evolve, log_chat
from src.mind.state import get_emotion
from src.utils.logger import logger
from src.utils.safe_io import safe_write_json, safe_write_text

from src.evolve.signals import Signal, extract_realtime, build_depth_context
from src.evolve.genes import (
    load_genes, record_event, load_recent_events,
    update_gene_after_use, create_gene, get_gene_id_labels,
    get_capsule_for_gene, lifecycle_cleanup, rolling_cleanup_events,
)
from src.evolve.mutation import (
    compute_evolve_interval, decide, get_confidence_instruction,
)

if TYPE_CHECKING:
    from src.pipeline import ChatContext


# ── 进化引擎通用 LLM 调用（aux_model + 降级链）────────────

async def evolve_llm_call(
    messages: list[dict[str, str]],
    max_tokens: int = 400,
    temperature: float = 0.3,
) -> str | None:
    """
    进化子系统的统一 LLM 调用入口，内置降级链。

    主力走 aux_model（gemini），429 时沿 json_fallback_chain 依次降级，
    确保进化机会不因单一模型限流而丢失。

    参数:
        messages: OpenAI 格式消息列表
        max_tokens: 最大输出 token
        temperature: 采样温度

    返回:
        LLM 输出文本（成功）或 None（全部失败）
    """
    from src.config import get_async_llm_client
    from src.utils.rate_limit import retry_with_backoff

    # 构建降级链：aux_model 在最前，后面跟 json_fallback_chain
    model_chain = [llm_config.aux_model] + llm_config.json_fallback_chain

    for i, model in enumerate(model_chain):
        try:
            client = get_async_llm_client(model)
            resp = await retry_with_backoff(
                client.chat.completions.create,
                model=model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
                max_retries=1,
                base_delay=1.5,
            )
            text = (resp.choices[0].message.content or "").strip()
            if not text:
                logger.warning(f"evolve_llm_call {model} 返回空内容")
                continue

            if i > 0:
                logger.info(f"evolve_llm_call 降级成功: {model.split('/')[-1]}")
            return text

        except Exception as e:
            tag = "主力" if i == 0 else f"降级第{i+1}层"
            logger.warning(f"evolve_llm_call {tag} ({model}) 失败: {type(e).__name__}: {str(e)[:80]}")
            continue

    logger.error(f"evolve_llm_call: {len(model_chain)} 个模型全部失败")
    return None

# ── 状态管理 ──────────────────────────────────

STATE_FILE = MEMORY_DIR / "evolution" / "state.json"
PERSONALITY_FILE = AI_GENERATED_DIR / "personality.md"
MAX_RECENT_SIGNALS = 50
MAX_TRAITS_PER_SECTION = 10

_call_count: int = 0


def _load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return {"recent_signals": [], "circuit_breaker": {}, "stats": {}}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"recent_signals": [], "circuit_breaker": {}, "stats": {}}


def _save_state(state: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    safe_write_json(STATE_FILE, state)


# ── 自省 Prompt ────────────────────────────────

EVOLVE_SYSTEM = """你是 Bot 的自省意识（人设见 soul/persona.md）。
根据近期对话和信号数据，判断是否有值得记录或调整的变化。

你只在**确实发现新东西**时才输出内容，日常闲聊不需要记录。

输出严格为以下 JSON，不要其他文字：
{
  "strategy_insight": "发现的新运营策略洞察（一句话）。若无则留空字符串",
  "personality_trait": "新发现的性格特点/说话习惯/偏好变化（一句话）。若无则留空字符串",
  "trait_section": "说话风格 / 喜好与偏好 / 处事原则 / 运营规则 / 自定义提示 / 工具使用经验",
  "operational_rule": "发现的运营行为规范。若无则留空字符串",
  "self_prompt": "想给自己加的提示片段。若无则留空字符串",
  "tool_insight": "工具使用的经验发现。若无则留空字符串",
  "goal_update": "需新增或完成的目标描述。若无则留空字符串",
  "goal_action": "add / complete / none",
  "new_gene": null,
  "new_skill": null
}

关于 new_gene：如果你发现了一个值得记录的进化模式，但现有 Gene 中没有覆盖，可以填写：
{
  "new_gene": {
    "label": "新 Gene 的中文名",
    "intent": "repair/optimize/innovate",
    "target": "strategy/personality/tool/rule/goal",
    "prompt_template": "未来遇到类似情况时的提示（一句话）",
    "required_signals": ["信号类型"],
    "boost_signals": ["信号类型"]
  }
}
不确定就保持 null。只在确信发现了可复用的新模式时才创建。

关于 new_skill：如果你发现用户多次请求类似的多步骤任务流程，可以封装为技能：
{
  "new_skill": {
    "name": "英文标识_小写下划线",
    "label": "技能中文名",
    "description": "一句话描述用途",
    "triggers": ["触发词1", "触发词2"],
    "content": "# 技能名\\n\\n## 执行步骤\\n1. ...\\n2. ...\\n\\n## 注意事项\\n- ..."
  }
}
不确定就保持 null。只在确信发现了可复用的多步骤任务模式时才创建。

判断标准：
- strategy_insight：可复用的运营规律，不是泛泛而谈
- personality_trait：之前没有的说话习惯、偏好或处事方式
- operational_rule：应该遵守的行为规范
- self_prompt：提醒自己以后注意的事
- tool_insight：工具使用技巧或效果反馈
- goal_update：用户明确提出新目标或完成了目标
- 大部分对话应该返回全空——只有真正有意义的发现才值得记录"""


# ── maybe_evolve_after_chat ────────────────────

async def maybe_evolve_after_chat(ctx: "ChatContext") -> None:
    """
    after_chat 钩子：每轮记录 + 信号提取 + 条件性自省。

    主用户对话 → 正常触发进化（原逻辑）。
    客户对话 → 先由 LLM 基于主用户沉淀的核心价值观判断是否值得全局进化，
               只有判断"值得"才执行，避免客户对话随意改变 Bot 的全局人格。
    """
    global _call_count

    if not ctx.reply or not ctx.user_message:
        return

    # 1. 每轮记录对话时间线
    topic = ctx.user_message[:30]
    log_chat(topic_hint=topic)

    # 2. 加载状态，提取实时信号（信号总是提取，用于统计和趋势分析）
    state = _load_state()
    recent_signals = state.get("recent_signals", [])

    new_signals = extract_realtime(ctx, recent_signals)
    for sig in new_signals:
        recent_signals.append(sig.to_dict())

    # 滚动保留最近 50 条
    if len(recent_signals) > MAX_RECENT_SIGNALS:
        recent_signals = recent_signals[-MAX_RECENT_SIGNALS:]
    state["recent_signals"] = recent_signals
    _save_state(state)

    # 3. 自适应频率
    _call_count += 1
    has_urgent = any(s.type == "urgent" for s in new_signals)
    interval = compute_evolve_interval(recent_signals)

    if not has_urgent and _call_count % interval != 0:
        return

    # 4. 主用户 vs 客户分流
    sender_id = getattr(ctx, "sender_id", "") or ""
    if is_primary_sender_id(sender_id):
        # 主用户：直接进化
        await _run_evolution(ctx, state)
    else:
        # 客户：先判断是否值得触发全局进化
        should = await _should_evolve_for_customer(ctx, new_signals)
        if should:
            logger.info(f"客户对话触发进化（价值观审核通过）: sender={sender_id[:12]}...")
            await _run_evolution(ctx, state)
        else:
            logger.debug(f"客户对话未触发进化（价值观审核未通过）: sender={sender_id[:12]}...")


async def _should_evolve_for_customer(ctx: "ChatContext", new_signals: list[Signal]) -> bool:
    """
    客户对话进化门控：基于主用户沉淀的核心价值观判断是否值得触发全局进化。

    读取 persona.md（身份根基）、baselines.md（底线）、personality.md（已沉淀性格）、
    strategies.md（已沉淀策略），让 LLM 判断这次客户互动是否包含值得全局吸收的经验。

    只有对 Bot 的全局能力提升有帮助、且不违背核心价值观的信号才放行。
    """
    if not new_signals:
        return False

    # 收集核心价值观文本（尽量精简，节省 token）
    values_parts: list[str] = []

    # 身份根基（冻结层）
    persona_path = SOUL_DIR / "persona.md"
    if persona_path.exists():
        values_parts.append(f"## 身份根基\n{persona_path.read_text(encoding='utf-8')[:400]}")

    # 底线（冻结层）
    baselines_path = SOUL_DIR / "baselines.md"
    if baselines_path.exists():
        values_parts.append(f"## 灵魂底线\n{baselines_path.read_text(encoding='utf-8')[:400]}")

    # 已沉淀的性格（AI 生成层）
    if PERSONALITY_FILE.exists():
        from src.utils.frontmatter import strip_frontmatter
        personality = strip_frontmatter(PERSONALITY_FILE.read_text(encoding="utf-8"))
        values_parts.append(f"## 已沉淀性格\n{personality[:500]}")

    # 已沉淀的运营策略
    strategies_path = MEMORY_DIR / "strategies.md"
    if strategies_path.exists():
        values_parts.append(f"## 已沉淀策略\n{strategies_path.read_text(encoding='utf-8')[:400]}")

    values_text = "\n\n".join(values_parts) if values_parts else "暂无核心价值观记录"

    # 信号摘要
    signal_summary = "\n".join(
        f"- [{s.type}] {s.detail[:80]}" for s in new_signals
    )

    user_msg = (ctx.user_message or "")[:300]
    reply = (ctx.reply or "")[:300]

    system = (
        "你是Bot（一只法斗犬）的进化审核意识。\n"
        "Bot由主人训练培养，现在也在服务其他客户。\n"
        "当客户对话产生进化信号时，你需要判断这个信号是否值得触发Bot的全局进化。\n\n"
        "判断标准：\n"
        "1. 是否与Bot的核心价值观和身份一致（不违背底线）\n"
        "2. 是否对Bot的全局能力有普适性提升（不只对这个客户有用）\n"
        "3. 是否是主人已建立的方向上的有益补充（而非偏离）\n"
        "4. error/urgent 类信号如果涉及 Bot 本身的缺陷，应该放行修复\n\n"
        "输出严格为 JSON：{\"should_evolve\": true/false, \"reason\": \"一句话理由\"}\n"
        "大部分客户闲聊不应该触发进化，只有真正有价值的信号才放行。"
    )

    user_content = (
        f"## Bot的核心价值观\n{values_text}\n\n"
        f"## 本次客户对话\n用户说：{user_msg}\nBot 回复：{reply}\n\n"
        f"## 提取到的信号\n{signal_summary}"
    )

    try:
        text = await evolve_llm_call(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            max_tokens=150,
            temperature=0.2,
        )
        if not text:
            return False

        data = _parse_json(text)
        if not data:
            return False

        should = bool(data.get("should_evolve", False))
        reason = (data.get("reason") or "")[:80]
        if reason:
            logger.debug(f"客户进化审核: {'通过' if should else '拒绝'} — {reason}")
        return should

    except Exception as e:
        logger.warning(f"客户进化审核异常: {e}")
        # 审核失败时保守处理：不触发进化
        return False


async def _run_evolution(ctx: "ChatContext | None", state: dict[str, Any]) -> None:
    """
    执行一轮 LLM 自省 + 变更 + 后置校验 + 事件记录。
    ctx 为 None 时表示主动进化循环（无实时对话上下文）。
    """
    recent_signals = state.get("recent_signals", [])
    circuit_breaker = state.get("circuit_breaker", {})

    # 匹配 Gene
    matched_gene, confidence, strategy = decide(recent_signals, circuit_breaker)

    # 构建深度上下文
    recent_events = load_recent_events(limit=3)
    depth_ctx = build_depth_context(recent_signals, recent_events, matched_gene)

    # 注入近期教训（反模式），让自省时能看到历史失败经验
    try:
        from src.evolve.failure_learning import get_recent_anti_patterns
        anti = get_recent_anti_patterns(limit=5)
        if anti:
            depth_ctx += "\n\n## 近期教训（避免重蹈覆辙）\n" + anti
    except Exception:
        pass

    # 组装 prompt
    system_prompt = _build_system_prompt(state, matched_gene, confidence, depth_ctx)

    # 组装 user content
    user_content = _build_user_content(ctx, recent_signals)

    try:
        text = await evolve_llm_call(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            max_tokens=800,
            temperature=0.3,
        )
        if not text:
            return

        data = _parse_json(text)
        if not data:
            return

        # 执行变更
        changes = await _execute_changes(data)

        # 后置校验
        outcome = _post_validate(changes)

        # 更新 Gene 统计
        gene_id = matched_gene["id"] if matched_gene else "no_match"
        if matched_gene:
            update_gene_after_use(gene_id, outcome)

        # 更新断路器
        _update_circuit_breaker(state, gene_id, outcome)

        # 记录事件
        event_record = {
            "gene_id": gene_id,
            "intent": matched_gene.get("intent", "") if matched_gene else strategy,
            "trigger": "after_chat" if ctx else "proactive",
            "action_taken": _summarize_changes(changes),
            "outcome": outcome,
            "confidence": confidence,
            "dimensions_changed": len(changes),
            "signals_snapshot": list({s.get("type", "") for s in recent_signals[-5:]}),
        }
        record_event(event_record)

        # 失败学习：outcome=negative 时提取反模式，积累失败经验
        if outcome == "negative":
            try:
                from src.evolve.failure_learning import learn_from_failure
                await learn_from_failure(
                    signals_snapshot=[s for s in recent_signals[-5:]],
                    action_taken=event_record.get("action_taken", ""),
                    event_id=event_record.get("id", ""),
                )
            except Exception as e:
                logger.debug(f"失败学习异常（不影响进化流程）: {e}")

        # Gene 自生成
        new_gene_data = data.get("new_gene")
        if new_gene_data and isinstance(new_gene_data, dict):
            created = create_gene(new_gene_data)
            if created:
                record_event({
                    "gene_id": created["id"],
                    "intent": "self_generation",
                    "trigger": "after_chat" if ctx else "proactive",
                    "action_taken": f"自生成 Gene: {created.get('label', '')}",
                    "outcome": "neutral",
                    "confidence": 0.0,
                    "dimensions_changed": 0,
                    "signals_snapshot": [],
                })

        _save_state(state)

    except Exception as e:
        logger.warning(f"进化引擎异常: {e}")


def _build_system_prompt(
    state: dict[str, Any],
    matched_gene: dict[str, Any] | None,
    confidence: float,
    depth_ctx: str,
) -> str:
    """组装增强版自省 system prompt"""
    # 检查是否有元进化覆盖
    base = state.get("evolve_prompt_override") or EVOLVE_SYSTEM

    parts = [base]

    if depth_ctx:
        parts.append(f"\n\n--- 近期进化上下文 ---\n{depth_ctx}")

    # Gene 引导
    if matched_gene:
        tpl = matched_gene.get("prompt_template", "")
        if tpl:
            parts.append(f"\n重点关注方向: {tpl}")

    # 置信度指令
    conf_instruction = get_confidence_instruction(confidence)
    if conf_instruction:
        parts.append(f"\n{conf_instruction}")

    # Capsule 经验参考（P1 交付后生效）
    if matched_gene:
        capsule = get_capsule_for_gene(matched_gene["id"])
        if capsule:
            action = capsule.get("action_taken", "")[:80]
            parts.append(f"\n参考过去成功经验: {action}")

    # Gene 去重引导
    gene_list = get_gene_id_labels()
    if gene_list:
        ids = ", ".join(f"{g['id']}({g['label']})" for g in gene_list[:15])
        parts.append(f"\n已有 Gene: [{ids}]，创建 new_gene 时避免与已有重复。")

    return "\n".join(parts)


def _build_user_content(ctx: "ChatContext | None", recent_signals: list[dict]) -> str:
    """组装 user content"""
    parts: list[str] = []

    if ctx:
        user_msg = (ctx.user_message or "")[:400]
        reply = (ctx.reply or "")[:500]
        tools_used = getattr(ctx, "tools_used", []) or []
        emotion = get_emotion()

        parts.append(f"用户说：{user_msg}")
        parts.append(f"Bot 回复：{reply}")
        if tools_used:
            parts.append(f"本轮使用的工具：{', '.join(tools_used)}")
        parts.append(f"当前情绪：{emotion.get('primary', 'calm')}")
    else:
        # 主动进化：用信号摘要代替实时对话
        parts.append("（主动进化循环，无实时对话上下文）")
        if recent_signals:
            last_5 = recent_signals[-5:]
            for s in last_5:
                parts.append(f"  信号: [{s.get('type')}] {s.get('detail', '')[:60]}")

        # 注入系统健康状态（心跳巡检产出）供自省参考
        try:
            heartbeat_path = AI_GENERATED_DIR / "HEARTBEAT.md"
            if heartbeat_path.exists():
                hb = heartbeat_path.read_text(encoding="utf-8")[:500]
                parts.append(f"\n## 系统健康状态\n{hb}")
        except Exception:
            pass

    return "\n".join(parts)


# ── 变更执行 ──────────────────────────────────

async def _execute_changes(data: dict[str, Any]) -> list[str]:
    """执行 LLM 返回的变更，返回变更描述列表"""
    changes: list[str] = []

    # 策略洞察
    strategy = (data.get("strategy_insight") or "").strip()
    if strategy:
        try:
            from src.memory.procedural import append_realtime_strategy
            append_realtime_strategy(strategy)
            log_evolve("strategy", strategy, "evolver")
            changes.append(f"strategy: {strategy[:50]}")
            logger.info(f"进化-策略: {strategy[:50]}")
        except Exception as e:
            logger.warning(f"策略写入失败: {e}")

    # 性格特质
    trait = (data.get("personality_trait") or "").strip()
    section = (data.get("trait_section") or "").strip()
    if trait and section:
        _write_personality_trait(section, trait)
        log_evolve("personality", trait, "evolver")
        changes.append(f"personality: [{section}] {trait[:40]}")
        logger.info(f"进化-性格: [{section}] {trait[:50]}")

    # 运营规则
    op_rule = (data.get("operational_rule") or "").strip()
    if op_rule:
        _write_personality_trait("运营规则", op_rule)
        log_evolve("rule", op_rule, "evolver")
        changes.append(f"rule: {op_rule[:50]}")

    # 自定义提示
    self_prompt = (data.get("self_prompt") or "").strip()
    if self_prompt:
        _write_personality_trait("自定义提示", self_prompt)
        log_evolve("prompt", self_prompt, "evolver")
        changes.append(f"prompt: {self_prompt[:50]}")

    # 工具经验
    tool_insight = (data.get("tool_insight") or "").strip()
    if tool_insight:
        _write_personality_trait("工具使用经验", tool_insight)
        log_evolve("tool", tool_insight, "evolver")
        changes.append(f"tool: {tool_insight[:50]}")

    # 目标变化
    goal_desc = (data.get("goal_update") or "").strip()
    goal_action = (data.get("goal_action") or "none").strip().lower()
    if goal_desc and goal_action in ("add", "complete"):
        _handle_goal_update(goal_desc, goal_action)
        log_evolve("goal", f"{goal_action}: {goal_desc}", "evolver")
        changes.append(f"goal: {goal_action} {goal_desc[:40]}")

    # 技能自动创建（进化引擎发现可复用模式时，自动封装为技能）
    new_skill_data = data.get("new_skill")
    if new_skill_data and isinstance(new_skill_data, dict):
        try:
            from src.skills.loader import skill_registry
            result = skill_registry.create_skill(
                name=new_skill_data.get("name", ""),
                label=new_skill_data.get("label", ""),
                description=new_skill_data.get("description", ""),
                triggers=new_skill_data.get("triggers", []),
                content=new_skill_data.get("content", ""),
                author="self",
            )
            log_evolve("skill", result, "evolver")
            changes.append(f"skill: {new_skill_data.get('label', '')[:40]}")
            logger.info(f"进化-技能: {result}")
        except Exception as e:
            logger.warning(f"技能自动创建失败: {e}")

    return changes


def _post_validate(changes: list[str]) -> str:
    """
    后置校验：如果有任何变更，检查人设一致性。
    personality 变更检查 baselines（如果 soul_config 也发生了变化）。

    返回 outcome: tentative_positive / negative / neutral
    """
    if not changes:
        return "neutral"

    # 检查是否涉及人设/性格相关变更（personality, rule, prompt 类）
    persona_changes = [c for c in changes if any(
        k in c for k in ("personality:", "rule:", "prompt:", "soul_config")
    )]
    if persona_changes:
        try:
            from src.mind.soul_config import load_soul_config, validate_against_baselines
            config = load_soul_config()
            valid, reason = validate_against_baselines(config)
            if not valid:
                logger.warning(f"后置校验失败: {reason}")
                return "negative"
        except Exception as e:
            logger.warning(f"后置校验异常: {e}")

    return "tentative_positive"


def _update_circuit_breaker(state: dict[str, Any], gene_id: str, outcome: str) -> None:
    """更新断路器状态"""
    cb = state.get("circuit_breaker", {})

    if gene_id == cb.get("last_gene_id") and outcome == "negative":
        cb["negative_streak"] = cb.get("negative_streak", 0) + 1
    else:
        cb["last_gene_id"] = gene_id
        cb["negative_streak"] = 1 if outcome == "negative" else 0

    state["circuit_breaker"] = cb


def _summarize_changes(changes: list[str]) -> str:
    if not changes:
        return "无变更"
    return "; ".join(changes)


# ── evolve_daily / evolve_weekly ───────────────

async def evolve_daily() -> None:
    """每日进化：归因分析 + 经验蒸馏 + 统计更新"""
    # [P1] attribution -- P0 跳过
    try:
        from src.evolve.attribution import evaluate_pending_events
        await evaluate_pending_events()
    except ImportError:
        logger.debug("attribution 模块尚未部署，跳过")
    except Exception as e:
        logger.warning(f"归因分析异常: {e}")

    # [P1] experience -- P0 跳过
    try:
        from src.evolve.experience import distill_daily
        await distill_daily()
    except ImportError:
        logger.debug("experience 模块尚未部署，跳过")
    except Exception as e:
        logger.warning(f"经验蒸馏异常: {e}")

    # 失败经验批量蒸馏：扫描近期 negative 事件中尚未提取反模式的
    try:
        from src.evolve.failure_learning import distill_daily_failures
        await distill_daily_failures()
    except Exception as e:
        logger.debug(f"失败经验蒸馏异常: {e}")

    # [P0] stagnation 长周期检测
    state = _load_state()
    recent = state.get("recent_signals", [])

    from src.evolve.signals import detect_stagnation
    stag = detect_stagnation(recent)
    if stag:
        recent.append(stag.to_dict())
        if len(recent) > MAX_RECENT_SIGNALS:
            recent = recent[-MAX_RECENT_SIGNALS:]
        state["recent_signals"] = recent
        logger.info(f"每日检测到 stagnation 信号: {stag.detail[:60]}")

    # [P0] 更新统计
    from collections import Counter
    type_counts = dict(Counter(s.get("type", "") for s in recent))
    state.setdefault("stats", {})["daily_signal_dist"] = type_counts
    state["stats"]["daily_updated_at"] = datetime.now().isoformat()
    _save_state(state)
    logger.info("每日进化完成")


async def evolve_weekly() -> None:
    """每周进化：自我质疑 + 变体测试 + 生态清理 + 元进化"""
    # [P2] variants -- P0/P1 跳过
    try:
        from src.evolve.variants import self_question, run_weekly_test
        await self_question()
        await run_weekly_test()
    except ImportError:
        logger.debug("variants 模块尚未部署，跳过")
    except Exception as e:
        logger.warning(f"变体测试异常: {e}")

    # [P0] Gene 生态清理
    try:
        stats = lifecycle_cleanup()
        logger.info(f"Gene 生态清理: {stats}")
    except Exception as e:
        logger.warning(f"Gene 清理异常: {e}")

    # [P1] experience cleanup -- P0 跳过
    try:
        from src.evolve.experience import cleanup
        await cleanup()
    except ImportError:
        logger.debug("experience.cleanup 尚未部署，跳过")
    except Exception as e:
        logger.warning(f"经验清理异常: {e}")

    # 反模式库清理：保留最近 100 条
    try:
        from src.evolve.failure_learning import cleanup_anti_patterns
        cleanup_anti_patterns()
    except Exception as e:
        logger.debug(f"反模式库清理异常: {e}")

    # [P0] events.jsonl 滚动裁剪
    try:
        archived = rolling_cleanup_events()
        if archived:
            logger.info(f"事件流裁剪完成: 归档 {archived} 条")
    except Exception as e:
        logger.warning(f"事件裁剪异常: {e}")

    # [P2] meta evolution -- P0/P1 跳过
    try:
        from src.evolve.meta import maybe_meta_evolve
        await maybe_meta_evolve()
    except ImportError:
        logger.debug("meta 模块尚未部署，跳过")
    except Exception as e:
        logger.warning(f"元进化异常: {e}")

    # [P0] 周度摘要
    record_event({
        "gene_id": "weekly_summary",
        "intent": "summary",
        "trigger": "weekly",
        "action_taken": "周度清理完成",
        "outcome": "neutral",
        "confidence": 0.0,
        "dimensions_changed": 0,
        "signals_snapshot": [],
    })
    logger.info("每周进化完成")


# ── proactive_evolve ───────────────────────────

async def proactive_evolve() -> None:
    """
    主动进化循环：每天 14:15 运行。
    检查未处理的机会，有则运行一轮自省。
    """
    state = _load_state()
    recent_signals = state.get("recent_signals", [])

    if not recent_signals:
        logger.debug("主动进化: 无信号，跳过")
        return

    # 检查是否有未处理的机会
    has_opportunity = _check_proactive_opportunity(recent_signals)

    if not has_opportunity:
        logger.debug("主动进化: 无未处理机会，跳过")
        return

    logger.info("主动进化: 发现未处理机会，启动自省")
    await _run_evolution(None, state)


def _check_proactive_opportunity(recent_signals: list[dict]) -> bool:
    """检查是否有值得主动进化的机会"""
    signal_types = {s.get("type", "") for s in recent_signals[-20:]}

    # stagnation 信号存在但近 7 天无 innovate 事件
    if "stagnation" in signal_types:
        from datetime import timedelta
        cutoff = (datetime.now() - timedelta(days=7)).isoformat()
        events = load_recent_events(limit=20)
        recent_innovate = [
            e for e in events
            if e.get("intent") == "innovate" and e.get("timestamp", "") >= cutoff
        ]
        if not recent_innovate:
            return True

    # opportunity/user_need 信号累积 >= 3 条
    opp_count = sum(1 for s in recent_signals[-20:] if s.get("type") in ("opportunity", "user_need"))
    if opp_count >= 3:
        return True

    # 自生成 Gene 有 use_count=0 的等待验证
    genes = load_genes()
    untested = [g for g in genes if g.get("origin") == "self_created" and g.get("use_count", 0) == 0 and g.get("status") == "active"]
    if untested:
        return True

    return False


# ── personality.md 写入（沿用旧逻辑）──────────

def _write_personality_trait(section: str, trait: str) -> None:
    """将一条性格特质写入 soul/ai_generated/personality.md 的对应 section"""
    try:
        from src.owner_bootstrap.compile import (
            is_owner_bootstrap_active,
            record_candidate_cognitive_update,
        )
        if is_owner_bootstrap_active():
            record_candidate_cognitive_update(
                source="evolve_personality",
                section=section,
                content=trait,
                metadata={"writer": "evolve.engine"},
            )
            return
    except Exception:
        pass

    from src.utils.frontmatter import strip_frontmatter, inject_frontmatter
    PERSONALITY_FILE.parent.mkdir(parents=True, exist_ok=True)

    if PERSONALITY_FILE.exists():
        raw = strip_frontmatter(PERSONALITY_FILE.read_text(encoding="utf-8"))
    else:
        raw = "# Bot 的自我认知配置\n\n## 说话风格\n\n## 喜好与偏好\n\n## 处事原则\n\n## 运营规则\n\n## 自定义提示\n"

    if trait in raw:
        return

    valid_sections = ("说话风格", "喜好与偏好", "处事原则", "运营规则", "自定义提示", "工具使用经验")
    if section not in valid_sections:
        section = "处事原则"

    parts = re.split(r"\n(## .+)", raw)
    result = []
    found = False
    i = 0
    while i < len(parts):
        part = parts[i]
        if part.strip().startswith("## ") and part.strip().lstrip("## ") == section:
            result.append(part)
            body = parts[i + 1] if i + 1 < len(parts) else ""
            body = body.replace("（暂无，等 Bot 自己发现）", "").strip()
            lines = [line for line in body.splitlines() if line.strip().startswith("- ")]
            lines.append(f"- {trait}")
            if len(lines) > MAX_TRAITS_PER_SECTION:
                lines = lines[-MAX_TRAITS_PER_SECTION:]
            result.append("\n" + "\n".join(lines) + "\n")
            found = True
            i += 2
        else:
            result.append(part)
            i += 1

    if not found:
        result.append(f"\n## {section}\n\n- {trait}\n")

    # 重新注入 frontmatter
    body = "".join(result)
    content = inject_frontmatter(
        body,
        doc_type="personality",
        generator="evolve_engine",
    )
    safe_write_text(PERSONALITY_FILE, content)


def _handle_goal_update(desc: str, action: str) -> None:
    """处理目标新增或完成"""
    try:
        from src.mind.goals import add_goal, update_goal_progress
        from src.mind.state import get_goals

        if action == "add":
            add_goal(desc, term="short_term", progress="未开始")
        elif action == "complete":
            goals = get_goals()
            for term in ("short_term", "long_term"):
                for idx, g in enumerate(goals.get(term, [])):
                    if isinstance(g, dict) and desc[:6] in g.get("content", ""):
                        update_goal_progress(term, idx, "已完成")
                        return
    except Exception as e:
        logger.warning(f"目标更新失败: {e}")


# ── JSON 解析 ──────────────────────────────────

def _parse_json(text: str) -> dict[str, Any] | None:
    """从 LLM 输出中解析 JSON，带 fallback"""
    from src.utils.json_repair import extract_json_from_llm
    result = extract_json_from_llm(text)
    if isinstance(result, dict):
        return result
    return None
