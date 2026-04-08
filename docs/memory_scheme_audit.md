# 记忆与消息存储核查报告

本文档对当前「情景记忆 + 对话历史 + 原始消息存储 + 主动推送」相关实现做完整核查，便于你逐项确认。

---

## 一、数据流总览

```
用户发消息
    │
    ▼
Pipeline.run(sender_id, chat_id, user_message, ...)
    │
    ├─► build_context → 各 ContextProvider 按顺序提供 system_prompt 片段
    │       │
    │       └─► EpisodicProvider: 近期对话记忆（保真最近 N 条 + 更早日摘要）
    │
    ├─► agent_run (soul_agent.run_with_context)
    │       │
    │       ├─► _get_history(chat_id) → 从 memory/chat_history/{chat_id}.json 加载
    │       ├─► agent.run(..., message_history=history)
    │       └─► _save_history(chat_id, result.all_messages()) → 按轮次裁剪 + 工具截断 800 字
    │
    └─► after_chat
            │
            └─► after_chat_write_episodic: append_note(用户: msg[:300] | 助手: reply[:200], user_id=sender_id)
                    → 写入 memory/users/{sender_id}/daily/YYYY-MM-DD.md
```

**原始消息旁路**  
飞书 / 微信通道会在消息进入 `Pipeline.run(...)` 前先调用 `store_raw_message(...)`，把入站消息异步写入 `memory/raw_messages/messages.sqlite3`。  
Bot 出站回复也会在各通道的 `send_*` 方法里调用同一个入口，按 `direction=incoming/outgoing` 统一落库，供后续查询或 UI 展示使用。

**主动推送（定时）**  
`outreach.proactive_think()` 使用 `get_recent_notes(4, user_id=PRIMARY_SENDER_ID)` + 今天尾部 2000 字 + 历史天 `get_or_create_digest()`，拼成「近期对话摘要」给 LLM 决策是否触达。

**日反思（23:30）**  
`reflect.engine.daily_reflect(user_id)` 读当日笔记 → LLM 生成反思 → 写策略/用户状态/反思文件 → `save_digest(today, result, user_id)` 预生成当天摘要缓存。

**启动预热**  
`main._warmup_digests()` 对 `list_user_ids()` 中每个用户、最近 6 天（不含今天）调用 `get_or_create_digest(d, user_id)`，缺摘要则走「反思提取或 LLM 生成」并落盘。

---

## 二、情景记忆（Episodic）

### 2.1 写入侧（唯一写入点）

| 项目 | 位置 | 说明 |
|------|------|------|
| 写入入口 | `main.after_chat_write_episodic` | 每轮对话后调用 |
| 格式 | `用户: {msg[:300]} | 助手: {reply[:200]}`，带 `[图]` 标记 | 单条一行，追加到当日文件 |
| 路径 | `memory/users/{sender_id}/daily/YYYY-MM-DD.md` | 多用户按 sender_id 隔离 |
| 兼容 | `memory/daily/` | 仅当 `user_id is None` 时使用（旧逻辑） |

**结论**：写入只有一处，按用户、按日追加，不覆盖、不删改，原始日志完整保留。

### 2.2 日摘要缓存层（读取时使用）

| 函数 | 用途 | 优先级（摘要来源） |
|------|------|---------------------|
| `get_or_create_digest(d, user_id)` | 主动推送、warmup | 1 缓存文件 2 反思提取 3 LLM 生成 4 话题链降级 |
| `get_digest_sync(d, user_id)` | EpisodicProvider（聊天热路径） | 1 缓存 2 反思提取 3 话题链降级（不调 LLM） |
| `save_digest(d, content, user_id)` | daily_reflect 结束时 | 由反思全文提取「今日洞察」「用户状态变化」写入 `{date}_digest.md` |

**摘要缓存路径**：`memory/users/{user_id}/daily/YYYY-MM-DD_digest.md`  

**话题链降级**（无缓存、无反思时）：从当日 raw 用 `\n(?=- 用户:)` 分条，每条取用户消息前 35 字，拼成 `主题1 → 主题2 → ...`，上限 200 字。避免「只取尾部 200 字」导致只看得到最后一段回复。

### 2.3 EpisodicProvider（注入到 system_prompt）

| 项目 | 值 | 说明 |
|------|-----|------|
| 数据范围 | 最近 7 天 | `_collect_recent_entries(days=7, user_id=ctx.sender_id)` |
| 条目边界 | `\n(?=- 用户:)` | 避免助手回复里的 Markdown 列表被拆成多条 |
| 保真层 | 最近最多 20 条 | 动态缩减到 raw_budget≈75%×4000 字符内，最少保留 5 条 |
| 摘要层 | 更早的日期 | 从今天往过去取日摘要，直到 digest_budget 用尽；摘要按日期正序排列 |
| 总上限 | 4000 字符 | 不突破，防止 system_prompt 过长 |

**结论**：聊天时按「轮次」保真最近对话，更早用日摘要；多用户用 `ctx.sender_id`，与当前对话用户一致。

---

## 三、对话历史（Chat History）

| 项目 | 值 | 说明 |
|------|-----|------|
| 存储 | `memory/chat_history/{chat_id}.json` | 按会话（chat_id）存储，与 sender 可能多对一 |
| 加载 | `_get_history(chat_id)` | 先内存缓存，再磁盘；用于 `agent.run(..., message_history=history)` |
| 保存 | `_save_history(chat_id, result.all_messages())` | 每轮 agent 跑完后调用 |
| 裁剪 | 按「用户轮次」 | 以 `UserPromptPart` 出现为轮次起点，保留最近 30 轮（完整 tool 链在内） |
| 工具结果 | 单条超 800 字截断 | `ToolReturnPart.content` 只保留前 800 字 + 「…(已截断)」 |
| SystemPrompt | 不落盘 | 保存前过滤掉 `SystemPromptPart`，每次请求重新 build_context |

**结论**：历史按会话、按轮次保留，工具大结果被截断，不丢轮次边界；与情景记忆（按用户、按日）互补。

---

## 四、主动推送（Outreach）

| 项目 | 值 | 说明 |
|------|-----|------|
| 对话来源 | `get_recent_notes(days=4, user_id=PRIMARY_SENDER_ID)` | 只读主用户最近 4 天 |
| 今天 | 原始笔记尾部 2000 字 | `c[-2000:]`，保证是「最新」对话 |
| 历史天 | `await get_or_create_digest(d, user_id=PRIMARY_SENDER_ID)` | 可能触发 LLM，适合定时任务 |
| 推送目标 | `_default_chat_id` | 首次用户发消息时在 proactive 模块中写入 |

**结论**：仅主用户、且用「今天尾部 + 历史天摘要」，无「取到旧内容」的截断方向问题。

---

## 五、一致性检查

### 5.1 用户 / 会话标识

- **情景记忆**：按 `sender_id`（谁说的话）→ `memory/users/{sender_id}/daily/`。
- **对话历史**：按 `chat_id`（哪个会话）→ `memory/chat_history/{chat_id}.json`。
- **主动推送**：用户维度用 `PRIMARY_SENDER_ID`，会话维度用 `_default_chat_id`。

若一个用户多设备/多会话，会有多个 chat_id，但情景记忆只有一份（按 sender_id）。设计上：记忆按人聚合，历史按会话聚合，一致。

### 5.2 今天的数据在「聊天」与「推送」中的用法

- **聊天**：EpisodicProvider 用 `_collect_recent_entries(7)`，包含今天；保真层里「最近 N 条」通常包含今天刚发生的对话；摘要层里「今天」若已有 digest（例如 23:30 已反思）也会出现。
- **推送**：今天用 `get_recent_notes(4)` 当天的全文，再取尾部 2000 字。

两处都优先用「最新」内容，一致。

### 5.3 摘要与原始的关系

- 原始：`append_note` 只追加，不删不改；`YYYY-MM-DD.md` 是完整日志。
- 摘要：`_digest.md` 和反思文件都是「只读/生成」，不改写原始日志。
- 日反思会写策略、用户状态、反思文件，并调用 `save_digest`，不修改 daily 的 md。

无互相覆盖问题。

---

## 六、潜在风险与建议

1. **list_user_ids() 为空时 warmup**  
   warmup 用 `list_user_ids()`，若尚无任何用户目录，不会为任何人生成摘要；等用户首次发消息后有目录，下次启动才会预热。可接受。

2. **多 chat_id、单 sender**  
   同一用户在不同群/私聊会有多个 chat_id，历史分散，但情景记忆和摘要按 sender 聚合，跨会话仍能看到「这人最近聊了什么」。符合当前设计。

3. **PRIMARY_SENDER_ID 与推送**  
   主动推送只针对主用户（PRIMARY_SENDER_ID），其他用户不会收到主动触达；他们的情景记忆和摘要照常积累。若未来要「多用户主动触达」，需在 outreach 里按用户遍历并区分 chat_id。

4. **工具结果 800 字**  
   大工具（如 xhs_search）返回被截到 800 字再写入历史，当轮模型已看过完整返回；截断只影响「后续轮次」对那次的回忆。若希望后续回忆更细，可酌情增大上限或对部分工具不截断（需改代码）。

5. **Episodic 摘要段含「今天」**  
   provide() 里摘要从 i=0（今天）往过去取；若今天尚未生成 digest，会走话题链。今天同时出现在「保真层」和「摘要层」时会有重复，但信息不冲突，仅略占 token。

---

## 七、结论

- **情景记忆**：单点写入、按用户按日、原始不删；读取分「保真最近 N 条」+「更早日摘要」，摘要来源有缓存/反思/LLM/话题链四级降级，边界用 `- 用户:` 解析，无「误拆条目」。
- **对话历史**：按 chat_id、按轮次 30 轮、工具 800 字截断，与情景记忆分工明确。
- **主动推送**：主用户、今天尾部 2000 + 历史天摘要，截断方向正确。
- **日反思与预热**：反思后写摘要缓存；启动为各用户补最近 6 天摘要，逻辑一致。

整体实现与「以轮次为单位、最近保真、超出用摘要、不丢原始」的设计一致，可按上述条目逐项对代码或行为做二次核对。
