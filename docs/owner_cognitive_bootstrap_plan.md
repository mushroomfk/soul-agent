# 主用户认知蒸馏与复刻底座实施方案

## 目标

- 在现有Bot架构上增加“主用户认知底座”，让 Bot 学会主用户的价值排序、推理路径、决策规则、表达习惯和稳定技能。
- 外层身份不切换，内核判断显著向主用户靠拢。
- V1 支持：文本、聊天记录、`md/txt/json/jsonl/docx/pdf`、图片/截图。音视频留到 V2。
- 在蒸馏之外，自动发现可复用技能、建立强化学习记录，并沉淀专业知识库。

## 核心原则

- 结构化蒸馏的核心是认知建模，不是资料摘要。
- 优先保证“像你判断”，其次保证“像你表达”。
- 冲突采用混合裁决：
  - 显式纠偏最高
  - 跨场景高重复行为证据次之
  - 单次表达和低置信总结最低
- 客户侧只继承脱敏后的通用方法论，不继承主用户私人表达和私人事实。

## 多用户隔离

- 主用户底座不是全局人格覆盖，而是按 `sender_id` 做权限分流。
- 主用户识别依赖 `PRIMARY_SENDER_ID / PRIMARY_SENDER_IDS` 白名单。
- `/owner-*` 命令只允许主用户私聊触发；群聊和普通用户不得进入导入、apply、纠偏链路。
- 运行时注入分两层：
  - 主用户：注入 `owner_seed.md` + 私有知识摘要
  - 其他用户：只注入 `owner_public.md`，且只能看到脱敏方法论
- 知识命中分权限：
  - 主用户检索允许 `include_private=True`
  - 其他用户只能命中 `privacy != private` 的知识 chunk
- 记忆层继续按现有多用户模型隔离：
  - 个人记忆按 `sender_id`
  - 群聊记忆按 `chat_id`
  - 群聊公开讨论不得回写私人画像
- 主用户稳定认知只允许通过主用户导入链路改写；其他用户的对话、记忆、策略更新都不得直接污染主用户底座。

## 结构化模型

- `CognitiveProfile`
  - `identity`
  - `value_hierarchy[]`
  - `reasoning_patterns[]`
  - `decision_policies[]`
  - `style_surface[]`
  - `knowledge_domains[]`
  - `repeatable_playbooks[]`
  - `anti_patterns[]`
  - `uncertainties[]`
- `EvidenceItem`
  - `source_type`
  - `source_id`
  - `snippet`
  - `dimension`
  - `confidence`
  - `recency_score`
  - `privacy`
- 认知规则保留三态：
  - `declared_self`
  - `observed_pattern`
  - `resolved_rule`

## 导入命令

- `/owner-import start`
- `/owner-import add-path <absolute_path>`
- `/owner-import build`
- `/owner-import apply`
- `/owner-import status`
- `/owner-import cancel`
- `/owner-correct <free text>`

## 蒸馏流程

1. `collecting`
2. `parsing`
3. `atomizing`
4. `clustering`
5. `synthesizing`
6. `scoring`
7. `applied / failed`

### 解析器

- `txt/md/json/jsonl`：直接解析
- `docx`：`python-docx`
- `pdf`：`pymupdf`
  - 优先抽文本
  - 无文本页转图片后作为图像素材
- `image`：复用现有视觉分析能力，默认可离线降级为文件名级别素材

### 五段蒸馏链

1. `Normalization`
2. `Atomic Extraction`
3. `Cross-Source Clustering`
4. `Cognitive Synthesis`
5. `Prompt Compilation`

## 评分口径

- 维度：
  - `reasoning_match`
  - `decision_match`
  - `value_match`
  - `style_match`
  - `fact_consistency`
- 权重：
  - `0.30 / 0.30 / 0.20 / 0.10 / 0.10`
- `apply` 门槛：
  - 总分 `>= 0.62`
  - `reasoning_match >= 0.55`
  - `decision_match >= 0.55`
  - `fact_consistency >= 0.50`

## 运行时接入

- 新增 `OwnerCognitionProvider`
- 蒸馏 `apply` 后自动生成 `owner_*` 技能，并刷新技能索引
- 技能激活会累计 `usage_count`、刷新 mastery/stage
- 纠偏、反思、策略改写会同时写入学习信号，供下一轮强化与重编译使用
- 注入顺序：
  1. `persona`
  2. `owner_cognition`
  3. `time_awareness`
  4. `growth_stage`
  5. `mind_state`
  6. `goals`
  7. `user_profile`
  8. `strategies`
  9. `evolution_bridge`
  10. `skills`
  11. `episodic`
  12. `semantic`

## 稳定产物

- `soul/owner_seed.md`
- `soul/owner_public.md`
- `memory/owner_bootstrap/latest_profile.json`
- `memory/owner_bootstrap/latest_scorecard.json`
- `memory/owner_bootstrap/evidence.sqlite3`
- `memory/owner_bootstrap/corrections.jsonl`
- `memory/owner_bootstrap/candidates_consumed.jsonl`
- `memory/owner_bootstrap/owner_knowledge.md`
- `memory/owner_bootstrap/knowledge/*.md`
- `memory/owner_bootstrap/skill_reinforcement.json`
- `memory/owner_bootstrap/learning_journal.md`
- `memory/owner_bootstrap/learning_signals.jsonl`
- `soul/ai_generated/skills/owner_*`

## 保护策略

- 当主用户认知底座启用后：
  - `evolve` 对 personality 的写入改进候选区
  - `reflect` 对 personality 的整理改写入候选区
  - `procedural` 对 strategies 的写入改写入候选区
- 稳定认知层只允许通过：
  - `/owner-import apply`
  - `/owner-correct`
- 候选区（`candidates.jsonl`）在下一次 build 时自动消费合入，消费后归档到 `candidates_consumed.jsonl`。
- 每维度最多消费 5 条候选，置信度 0.72、优先级 0.5，排在稳定规则之后。
- 候选消费采用原子 `take/archive`：
  - `append` 与 `take` 共用同一把旁路锁
  - `build` 读取到的候选与被清空的候选必须是同一批
  - 避免并发下出现“新候选被清空，但没进本次 build”的丢信号问题

## 公开层脱敏

- `compile_owner_public` 执行内容级脱敏：
  - 过滤全部证据为 `privacy=private` 的规则
  - 过滤包含私人事实标记的规则（地域、营收、复购率等）
  - 第一人称替换：`我的 → 主用户的`、`我会 → 应当` 等

## 评分策略

- `bootstrap_only` 模式（无聊天记录）施加 0.88 惩罚系数
- `bootstrap_only` 模式门槛提升至 0.72（正常为 0.62）
- `bootstrap_only` 模式额外要求 `stable_rule_count >= 5`
- scorecard 增加 `warnings` 列表和 `bootstrap_penalty` 字段

## 测试要求

- 命令权限
- 文件解析
- 认知建模
- 运行时注入
- 纠偏链路
- `pytest`
- `compileall`
- `ruff`

## 当前实现说明

- 已实现可离线运行的启发式蒸馏主链。
- 通过 `OWNER_BOOTSTRAP_USE_LLM=true` 可开启模型增强抽取。
- 默认情况下，本地测试不会依赖外部模型调用。
- `repeatable_playbooks` 会优先编译成 `owner_*` 技能；若流程证据不足，则回退用高置信 `knowledge_domains` 生成技能骨架。
- 已实现技能强化状态管理：`seed -> practice -> reinforced -> mastered`。
- 技能激活使用文件锁（`safe_read_modify_write_json`）保证并发安全。
- 聚类冲突检测使用全对比较（declared × observed 所有组合的平均相似度）。
- 非 LLM 模式下图片素材优雅跳过，不产生空原子单元。
- wiki 索引重建失败会记录 warning 日志，不再静默吞掉异常。
- Provider 层使用 `asyncio.to_thread` 包装同步文件 IO，避免阻塞事件循环。
- 已实现专业知识库摘要和领域知识页编译，并接入 `memory/INDEX.md` 索引。
- 已实现知识命中链路：`owner_knowledge.md / knowledge/*.md / owner_* skills` 会被切成分层 chunk，写入 `knowledge_chunks.json` 与 `knowledge_graph.json`。
- 检索策略采用混合召回：关键词匹配 + 本地 embedding + 图谱边扩展 + 父块回填。
- 查询模式分为 `global / local / skill`，分别偏向摘要块、领域块和技能块。
- 中文查询会先做智能归一化：连接词切分 + 中文短语滑窗 token + ASCII 词保留，降低“小红书运营 / 数据复盘 / 选题框架”这类自然短语被切坏后的漏召回。
- 召回打分采用“相关性优先，先验后置”：
  - 先计算 `lexical / semantic / link_match` 三类相关性信号
  - 只有达到最小信号阈值，才允许叠加 `doc_type / level / confidence` 先验
  - 没有实质相关性时，chunk 不得仅靠先验进入 top-k，避免误命中
- 当前知识命中链的验收口径：
  - 相关问题必须命中对应 domain / skill chunk
  - 明显无关问题必须返回空结果或只走常驻认知底座，不得强行召回知识块
  - 技能型问题优先返回 `owner_*` 技能块，再由父块回填补全上下文
