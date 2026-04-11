# 主用户认知蒸馏 Runbook

## 使用前提

- 仅主用户私聊可用。
- 建议先准备一批能体现主用户认知风格的资料：
  - 聊天导出
  - 方法论文档
  - PDF / DOCX
  - 截图 / 思维导图 / 公开表达材料

## 多用户隔离边界

- `/owner-import *` 和 `/owner-correct` 只允许主用户私聊执行。
- 主用户对话读取 `owner_seed.md`；其他用户只读取 `owner_public.md`。
- 主用户知识检索允许命中私有 chunk；其他用户只能命中公开 chunk。
- 群聊内容只作为群聊公开讨论处理，不得直接污染主用户私人画像。
- 其他用户的日常进化、策略更新、语义记忆不会直接改写主用户稳定底座。

## 标准流程

### 1. 启动导入任务

```text
/owner-import start
```

执行后进入素材采集状态。

### 2. 追加素材

方式一：直接在私聊里继续发文本或图片。

方式二：导入本地文件或目录：

```text
/owner-import add-path /absolute/path/to/materials
```

支持格式：

- `txt`
- `md`
- `json`
- `jsonl`
- `docx`
- `pdf`
- `png/jpg/jpeg/bmp/gif/webp`

### 3. 构建蒸馏结果

```text
/owner-import build
```

返回内容会包含：

- 当前任务状态
- 素材数
- 原子单元数
- 聚类数
- `bootstrap_only`
- 五项评分
- 是否允许 `apply`

### 4. 应用稳定底座

```text
/owner-import apply
```

成功后会更新：

- `soul/owner_seed.md`
- `soul/owner_public.md`
- `memory/owner_bootstrap/latest_profile.json`
- `memory/owner_bootstrap/latest_scorecard.json`
- `memory/owner_bootstrap/evidence.sqlite3`
- `memory/owner_bootstrap/owner_knowledge.md`
- `memory/owner_bootstrap/knowledge/*.md`
- `memory/owner_bootstrap/skill_reinforcement.json`
- `memory/owner_bootstrap/learning_journal.md`
- `soul/ai_generated/skills/owner_*`
- `memory/owner_bootstrap/knowledge_chunks.json`
- `memory/owner_bootstrap/knowledge_graph.json`

附带动作：

- 自动从 `repeatable_playbooks` 与高置信 `knowledge_domains` 沉淀 `owner_*` 技能
- 自动重算技能 mastery/stage，并刷新专业知识库摘要
- 自动把知识库切成分层 chunk，并建立领域/技能/父子关系图谱边

### 5. 查看状态

```text
/owner-import status
```

### 6. 取消任务

```text
/owner-import cancel
```

## 纠偏

当你发现系统“这不是我会怎么想/怎么说”时，直接用：

```text
/owner-correct 不像我的是空泛安慰，像我的是先说结论再拆逻辑。
```

行为说明：

- 若当前有激活的 collecting 任务：作为高优先级纠偏素材进入本轮导入
- 若当前已有稳定底座：直接更新最新画像并局部重编译

纠偏后的附带效果：

- 增加学习信号，抑制错误模式继续被强化
- 重新编译 `owner_*` 技能与知识页
- 刷新技能强化状态

## 评分解释

- `reasoning_match`
  - 是否像主用户那样拆问题、抓前提、走推理路径
- `decision_match`
  - 是否像主用户那样处理风险、止损、升级、拒绝
- `value_match`
  - 是否守住主用户的原则和优先级
- `style_match`
  - 是否接近主用户的表达习惯
- `fact_consistency`
  - 是否存在明显冲突或未解决不确定项

## 回滚

每次 `apply` 前都会自动快照：

- `memory/owner_bootstrap/snapshots/<timestamp>/`

若要人工回滚，至少恢复：

- `owner_seed.md`
- `owner_public.md`
- `latest_profile.json`
- `latest_scorecard.json`
- `evidence.sqlite3`

## 候选区说明

当主用户认知底座已生效后，系统的日常进化/反思不会直接改稳定认知，而是写入：

- `memory/owner_bootstrap/candidates.jsonl`

### 候选消费机制

候选记录会在下一次 `/owner-import build` 时自动消费：

1. 每条候选按内容关键词分类到对应认知维度（复用 `atomize` 的维度分类逻辑）
2. 转为低优先级认知规则（置信度 0.72，优先级 0.5）
3. 合入 profile 的对应维度，排在稳定规则之后
4. 每维度最多消费 5 条候选，防止大量候选淹没稳定规则
5. 消费后归档到 `candidates_consumed.jsonl` 并清空源文件

并发保证：

- 候选区的追加写入和 build 消费共用同一把文件锁
- `build` 会原子读取并清空 `candidates.jsonl`
- 被归档到 `candidates_consumed.jsonl` 的记录，必须与本次实际消费的记录完全一致
- 这样可以避免并发下“新候选刚写入就被清空，但没被本轮 build 吃进去”的丢信号问题

系统还会同时写入：

- `memory/owner_bootstrap/learning_signals.jsonl`

用途：

- 记录 `owner-correct`
- 记录 `reflect/evolve/procedural` 的候选更新
- 记录 `owner_*` 技能激活带来的强化事件

这些信号会在下一次 `apply` 时参与技能强化和知识库重编译。

## 评分警告

当 `bootstrap_only=true`（仅文件导入、无聊天记录）时，scorecard 会包含：

- `bootstrap_penalty: 0.88` — 总分乘以 0.88 作为折扣
- `warnings: ["无聊天记录交叉验证，评分仅基于覆盖度"]`
- 门槛从 0.62 提升到 0.72
- 额外要求稳定规则数 >= 5

## 公开层脱敏

`owner_public.md` 会执行内容级过滤：

- 过滤掉全部证据为 `private` 的规则
- 过滤掉包含私人事实的规则（地域、营收、复购率等）
- 第一人称替换（`我的 → 主用户的`、`我会 → 应当` 等）

## 技能强化说明

- `owner_*` 技能由稳定认知自动生成，不需要手工维护。
- 技能每次被 `activate_skill` 调用，都会累计 `usage_count`。
- 系统根据 `confidence + usage_count + candidate_updates - correction_count` 计算 `mastery_score`。
- stage 分为 `seed / practice / reinforced / mastered`。

状态文件：

- `memory/owner_bootstrap/skill_reinforcement.json`
- `memory/owner_bootstrap/learning_journal.md`

## 知识命中说明

- 运行时不再只注入整份知识摘要。
- 系统会根据当前问题，从 `knowledge_chunks.json` 里做混合检索：
  - 关键词匹配
  - 本地 embedding 相似度
  - 图谱边扩展
  - 父块回填
- 中文查询会先做归一化：
  - 保留 ASCII 词
  - 对中文查询按常见连接词、疑问词做切分
  - 对切分后的中文短语生成 3-6 字滑窗 token，减少自然短语被粗暴切断后的漏召回
- 命中保护规则：
  - chunk 必须先具备 `lexical / semantic / link_match` 至少一种相关性信号
  - `doc_type / level / confidence` 只作为重排先验，不得单独让无关 chunk 进入 top-k
  - 若问题与知识库明显无关，检索应返回空，由常驻认知底座继续回答
- 查询模式分三类：
  - `global`：总体、框架、全局类问题，优先命中摘要块和 section 块
  - `local`：具体概念或判断问题，优先命中领域 detail 块
  - `skill`：怎么做、步骤、流程类问题，优先命中技能块和 linked skill

### 命中自检

- 相关问题检查：
  - 例如“怎么做小红书选题和数据复盘”必须命中对应 `knowledge_domain` 或 `owner_*` skill chunk
- 无关问题检查：
  - 例如与主用户知识域无关的理论问题，不应仅因 chunk `confidence` 高就被误召回
- 若发现误命中，优先检查：
  - 中文 token 是否切坏
  - chunk 关键词是否缺失
  - 先验权重是否压过真实相关性

## 开发验证

建议在每次核心改动后执行：

```bash
./.venv/bin/python -m pytest -q
./.venv/bin/python -m compileall src
./.venv/bin/ruff check src tests
```

## 可选增强

默认蒸馏链可离线跑，不依赖外部模型。

若希望启用模型增强原子抽取与图像理解，可设置：

```bash
export OWNER_BOOTSTRAP_USE_LLM=true
```

再执行 build。
