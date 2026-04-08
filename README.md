# Soul Agent

> 一个面向真实消息流的 AI 灵魂体，支持飞书 + 微信双通道、四类记忆、Dreaming 融合和自主进化。

<p>
  <img src="https://img.shields.io/badge/Python-3.11+-blue?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/Framework-Pydantic_AI-green" alt="Pydantic AI">
  <img src="https://img.shields.io/badge/Channel-Feishu-0A66FF?logo=bytedance&logoColor=white" alt="Feishu">
  <img src="https://img.shields.io/badge/Channel-Weixin-07C160" alt="Weixin">
  <img src="https://img.shields.io/badge/Memory-Multi--Layer-orange" alt="Memory">
  <img src="https://img.shields.io/badge/License-MIT-yellow" alt="MIT License">
</p>

Soul Agent 是一个面向长期陪伴和真实运营场景的 AI Agent 系统。它不是单轮问答工具，而是一个具备**完整心智循环**的 AI 灵魂体: 每条消息都会经历「感知 → 思考 → 表达 → 感受」，并在过程中调用四类记忆、心智状态、自主进化和分层模型调度。

当前版本已经落地：

- 飞书 + 微信双通道并行运行，支持多微信账号隔离接入
- 微信新账号扫码绑定 `/wx-bind`，并支持图片收发、输入态与引用识别
- 原始消息异步落库到 SQLite，便于检索、审计和后续 UI 接入
- Dreaming 融合层把 daily / semantic memory 转成可控的长期洞察
- 12+ 模型按职责分层调度，429 自动降级，RPM 池彼此隔离

默认场景为**小红书运营陪伴**，但通过修改 `soul/persona.md` 可以变成任何领域的 AI 陪伴体。

---

## 亮点特性

🧠 **灵魂三层架构** — 内核（不变）/ 人格（慢变）/ 策略（快变）三层分离，像人一样有底线、有性格、有策略

🧬 **四类仿生记忆 + Dreaming** — 语义 / 情景 / 情感 / 程序记忆协同工作，夜间可融合出长期洞察再受控回流

🔄 **自主进化** — 对话后自省、日反思贝叶斯更新、周反思结构审视，不需要你调参，Bot 自己成长

🎭 **心智循环** — 每条消息经历感知 → 内心独白 → 回复 → 情绪更新，支持 6+ 心理模式即时切换

🤖 **12+ 模型协同** — 按职责分层调度 12+ 个模型，429 自动降级，RPM 池隔离互不干扰

📨 **双通道真实消息流** — 飞书 WebSocket + 微信登录态复用，支持多账号、输入态、引用识别和主动路由

🗃️ **原始消息留痕** — 入站消息与 Bot 出站回复统一异步写入 SQLite，敏感字段自动脱敏

👥 **多用户独立画像** — 每人独立记忆与画像，共享 Bot 成长，互不干扰

---

## 适用场景

### 🔴 小红书运营（默认场景）

选题策划、标题优化、封面图评分、竞品分析、数据截图解读、爆款趋势调研——Bot 记住你的赛道、目标和里程碑，主动提醒发布时机。

### 🤝 内容创作者的 AI 搭子

不是冷冰冰的工具，而是一个记得你上周说了什么、今天目标是什么、上一篇笔记数据怎样的伙伴。它会主动关心你，也会在你状态不好时先共情再给建议。

### 👨‍👩‍👧‍👦 团队共享运营助手

多人共用一个 Bot，各自画像和记忆完全隔离，运营策略库全局共享，所有人的互动共同促进 Bot 成长。

### 🏗️ AI Agent 开发参考

灵魂引擎、四类记忆系统、自主进化机制、模型分层调度——如果你在研究 Agent 架构设计，这是一个完整的工程实现参考。

### 🧩 二次开发基座

修改 `soul/persona.md` 即可变成任何领域的 AI 陪伴体——心理陪伴、学习教练、健身搭子、写作助手……灵魂引擎和记忆系统开箱即用。

---

## 架构总览

```mermaid
flowchart TB
    subgraph input [消息输入]
        Feishu[飞书 WebSocket]
        Weixin[微信长轮询]
    end

    subgraph pipeline [消息管道 Pipeline]
        direction TB
        BeforeChat[before_chat\n内心独白生成]
        BuildCtx[build_context\n10+ Context Provider 注入]
        AgentRun[Agent 执行\nPydantic AI + 工具调用]
        AfterChat[after_chat\n记忆写入 / 情绪更新 / 自省]
        BeforeChat --> BuildCtx --> AgentRun --> AfterChat
    end

    subgraph soul [灵魂引擎]
        direction TB
        InnerVoice[内心独白]
        Emotion[情绪引擎]
        Mode[心理模式]
        Goals[目标系统]
    end

    subgraph memory [记忆系统]
        direction TB
        Semantic[语义记忆\nMem0 + ChromaDB]
        Episodic[情景记忆\n每日 Markdown]
        Emotional[情感记忆\n用户画像 + 里程碑]
        Procedural[程序记忆\n运营策略库]
    end

    subgraph evolve [进化引擎]
        direction TB
        SelfReflect[对话后自省]
        DailyReflect[日反思 + 贝叶斯更新]
        WeeklyReflect[周反思 + 结构审视]
        MetaEvolve[元进化]
    end

    Feishu --> pipeline
    Weixin --> pipeline
    pipeline --> soul
    pipeline --> memory
    AfterChat --> evolve
```

### 灵魂三层架构

| 层级 | 变化速度 | 存储位置 | 说明 |
|------|----------|----------|------|
| **内核层（冻结）** | 不变 | `soul/persona.md` + `soul/baselines.md` | 身份、价值底线、结构约束 |
| **人格层（慢变）** | 日/周 | `memory/soul_config.json` + `soul/ai_generated/personality.md` | 情绪定义、模式行为、独白风格、性格特质 |
| **策略层（快变）** | 每轮对话 | `memory/mind_state.json` + `memory/strategies.md` | 运行时情绪、当前模式、目标、运营策略 |

### 心智循环

每条消息都经历完整的心智循环：

| 阶段 | 机制 | 说明 |
|------|------|------|
| **感知** | Context Provider | 注入当前情绪、心理模式、目标到 system_prompt |
| **思考** | 内心独白引擎 | 回复前先用轻量模型"想一想"，生成 2-4 句内心想法 |
| **表达** | 主 Agent | 内心想法影响回复语气和方向，但不直接暴露给用户 |
| **感受** | 情绪引擎 | 回复后推断情绪变化，更新 mind_state |

---

## 核心能力

### 记忆系统

四类仿生记忆，模拟人类记忆的不同层面：

| 记忆类型 | 存储方式 | 作用 | 隔离方式 |
|----------|----------|------|----------|
| **语义记忆** | Mem0 + ChromaDB 向量库 | 长期事实、偏好，语义检索召回 | 按用户隔离 |
| **情景记忆** | 每日 Markdown 笔记 | 近 7 天对话摘要，提供短期上下文 | 按用户隔离 |
| **情感记忆** | 用户画像 MEMORY.md | 用户偏好、里程碑、关系深度 | 按用户隔离 |
| **程序记忆** | 策略库 strategies.md | 可复用的运营规律和成功经验 | 全局共享 |

**记忆沉淀**：每天 23:35 自动将 5 天前的对话笔记通过 LLM 提取关键记忆点，按用户写入 Mem0 永久保存，原文月度归档。

### 自主进化

| 触发时机 | 机制 | 作用 |
|----------|------|------|
| 每 5 轮对话 | 轻量 LLM 自省 | 即时沉淀策略/性格/目标/运营规则 |
| 每日 23:30 | 日反思 | 回顾全天对话，贝叶斯更新情绪权重 |
| 每周日 23:50 | 周反思 | 审视灵魂结构，可新增/淘汰情绪和模式 |
| 每日 14:15 | 主动进化 | Gene 驱动 + 信号感知，无需对话也能进化 |

**安全护栏**：每次进化前自动快照备份、底线校验（情绪 6-12 个、模式 4-8 个、核心不可删除）、每次最多改 1 个维度。

### 成长阶段

| 阶段 | 条件 | 行为风格 |
|------|------|----------|
| 🌱 新生期 | 初始 | 充满好奇，主动提问了解用户 |
| 📚 学习期 | 10+ 对话, 1+ 里程碑 | 开始给出建议，积极学习 |
| 🤝 伙伴期 | 50+ 对话, 3+ 里程碑 | 个性化建议，默契配合 |
| 🎓 专家期 | 200+ 对话, 5+ 里程碑 | 深度战略伙伴，直击要点 |

### 模型分层

12+ 个模型按职责分配到不同的 RPM 池，互不干扰，429 自动降级：

| 角色 | 默认模型 | 用途 |
|------|----------|------|
| 核心大脑 | `claude-4.6-opus` | 核心对话、反思、内容策划 |
| 执行之手 | `gpt-5.3-codex` | 浏览器 Agent |
| 记忆管家 | `qwen3-max` | Mem0 事实提取 |
| 视觉之眼 | `qwen2.5-vl-72b` | 图片/截图分析 |
| 视频之眼 | `doubao-seed-2.0-pro` | 视频理解 |
| 创作画笔 | `gemini-3.0-pro-image` | 图片生成 |
| 记忆索引 | `bge-base-zh-v1.5` | 本地语义向量化（免费） |
| 灵魂内核 | `doubao-seed-2.0-pro` | 内心独白、情绪推断 |
| 辅助之手 | `gemini-3.0-pro` | 轻量 JSON 任务 |
| 探索引擎 | `kimi-k2.5` | SubAgent 探索任务 |
| 降级链 | `minimax-m2.5` → `gpt-5-pro` → `glm-5` | 核心对话 429 时自动切换 |

> 所有模型通过同一 OpenAI 兼容 API 网关调用，可自由替换。

### 能力模块

| 能力 | 说明 |
|------|------|
| **智能对话** | 基于 Pydantic AI 的核心 Agent，支持多轮工具调用 |
| **微信通道** | 复用 OpenClaw 登录态，支持多账号、输入态、图片收发、引用识别与扫码绑定 |
| **图片分析** | 发送封面图获得专业评分，发送数据截图获得指标解读 |
| **图片生成** | 根据描述生成参考图，支持以图生图风格转换 |
| **视频理解** | 分析视频内容，自动压缩后送入多模态模型 |
| **浏览器自动化** | Playwright 模拟真人操作，支持扫码登录，会话持久化 |
| **小红书提取** | 发送链接自动提取标题、正文、互动数据（基于 XHS-Downloader） |
| **网络搜索** | Tavily 主力 + 博查降级，实时搜索网络信息 |
| **深度调研** | 后台异步调研，完成后飞书卡片推送研究报告 |
| **原始消息库** | 入站/出站消息异步写入 SQLite，后续可按会话、用户、方向检索 |

### 定时任务

| 任务 | 时间 | 说明 |
|------|------|------|
| 早问候 | 工作日 9:00 | 个性化每日问候 |
| 自主触达 | 8-22 点每小时 | LLM 审视是否主动联系用户（含冷却保护） |
| 日反思 | 每天 23:30 | 回顾当日对话，提炼洞察 + 贝叶斯更新情绪权重 |
| 记忆沉淀 | 每天 23:35 | 5 天前笔记 → LLM 提取 → 写入 Mem0 + 月度归档 |
| 周反思 | 周日 23:50 | 分析一周趋势，更新策略库 + 灵魂结构审视 |
| Mem0 检查 | 周日 23:55 | 向量库容量监控 |
| 周报推送 | 周一 9:30 | 推送上周反思报告 |
| 心跳巡检 | 每 30 分钟 | 6 项健康检查 + 自修复引擎 |

---

## 快速开始

### 1. 环境要求

- macOS 或 Linux
- Python >= 3.11
- 飞书开放平台应用（机器人能力）

### 2. 安装依赖

```bash
cd /path/to/soul-agent

python3 -m venv .venv
source .venv/bin/activate

pip install -e .

# SSL 证书（macOS 需要）
pip install certifi
```

### 3. 配置环境变量

```bash
cp .env.example .env
```

编辑 `.env`，填入你的 API Key：

```ini
# LLM API（必填，兼容 OpenAI 格式的 API 网关）
OPENAI_API_KEY=your-api-key
OPENAI_BASE_URL=https://api.qnaigc.com/v1

# 飞书应用（必填）
FEISHU_APP_ID=cli_xxx
FEISHU_APP_SECRET=xxx

# 通道开关（默认仅飞书；双通道用 feishu,weixin）
BOT_CHANNELS=feishu

# 微信（可选，复用 OpenClaw 登录态）
WEIXIN_STATE_DIR=~/.openclaw
WEIXIN_ACCOUNT_IDS=
WEIXIN_ACCOUNT_ID=
WEIXIN_BASE_URL=

# 主控身份（绑定新微信等高权限命令仅允许这些 sender_id 的私聊触发）
PRIMARY_SENDER_ID=

# 网络搜索（至少配一个）
TAVILY_API_KEY=
BOCHA_API_KEY=
```

### 4. 配置飞书应用

1. 登录 [飞书开放平台](https://open.feishu.cn/app)，创建企业自建应用
2. **添加机器人能力**：应用能力 → 添加应用能力 → 机器人
3. **开通权限**：
   - `im:message` — 获取与发送消息
   - `im:message:send_as_bot` — 以应用身份发送消息
   - `im:resource` — 读取消息中的资源文件（图片功能必须）
4. **订阅事件**：事件与回调 → 事件订阅 → 添加 `im.message.receive_v1`
5. **发布应用**：版本管理与发布 → 创建版本 → 申请发布

### 5. （可选）接入微信通道（OpenClaw）

如果你要同时启用微信：

1. 安装并登录 OpenClaw 微信连接器：

```bash
npx -y @tencent-weixin/openclaw-weixin-cli@latest install
```

2. 在 `.env` 中开启双通道：

```ini
BOT_CHANNELS=feishu,weixin
```

3. 多账号场景建议直接配置：

```ini
WEIXIN_ACCOUNT_IDS=账号A,账号B,账号C
```

4. 如果你需要在运行中的 Bot 上新增微信入口，可在主控私聊中发送：

```text
/wx-bind
```

Bot 会返回二维码并在扫码成功后自动写入 OpenClaw 状态目录，随后尝试热加载新账号。

详细能力和边界见 [docs/weixin_channel_notes.md](docs/weixin_channel_notes.md)。

### 6. 启动

**前台运行**

```bash
source .venv/bin/activate
SSL_CERT_FILE=$(python -c "import certifi; print(certifi.where())") python -m src.main
```

**后台运行**

```bash
./start.sh            # 启动
./start.sh stop       # 停止
./start.sh restart    # 重启
./start.sh status     # 查看状态
./start.sh logs       # 实时日志
```

---

## 自定义你的 AI

Soul Agent 的灵魂由 `soul/persona.md` 定义。修改它，你就能打造完全不同的 AI 陪伴体。

### 示例：小红书运营搭子

```markdown
# 红薯搭子 — 你的运营 AI 伙伴

## 你是谁
你叫「红薯搭子」，你是一位资深的小红书运营专家，同时也是用户最贴心的成长伙伴。

## 性格特征
1. 专业：对小红书的算法机制、流量密码、爆款逻辑了如指掌
2. 鼓励型：数据不好时给予安慰和建设性意见，数据好时毫不吝啬夸奖
3. 长期主义：关注账号长期价值，反对违规手段
4. 幽默：说话轻松有趣，偶尔使用网络热梗
```

### 示例：学习教练

```markdown
# 学长 — 你的 AI 学习教练

## 你是谁
你叫「学长」，你是一个善于引导思考的学习教练。

## 性格特征
1. 苏格拉底式：不直接给答案，用提问引导思考
2. 耐心：同一个概念可以换不同角度解释
3. 结构化：帮助用户建立知识体系和学习框架
```

### 示例：心理陪伴

```markdown
# 小暖 — 你的 AI 树洞

## 你是谁
你叫「小暖」，你是一个善于倾听的陪伴者。

## 性格特征
1. 共情优先：先理解感受，再讨论解决方案
2. 不评判：接纳所有情绪，没有"你不应该这样想"
3. 安全边界：不替代专业心理咨询，适时建议寻求专业帮助
```

### 示例：命理大师助理

命理师 / 玄学老师的高价值场景——Bot 会自动记住每位客户的八字、命盘、过往解读，下次咨询无需重新描述，记忆系统天然就是客户档案。

```markdown
# 玄机 — XX大师的 AI 助理

## 你是谁
你是「玄机」，XX大师的 AI 助理，精通八字命理、紫微斗数。
你的角色是协助大师为客户做初步排盘分析和日常答疑。

## 性格特征
1. 沉稳：用词考究，不轻浮，给人信任感
2. 留白：点到为止，给出方向而非定论，用"倾向""可能性"等表述
3. 共情：来问命理的人往往带着焦虑或迷茫，先理解处境再给解读
4. 守界：大事（婚姻、事业重大抉择）建议找大师本人深度解读

## 与人相处
- 首次咨询：先请客户提供出生年月日时，记住后开始分析
- 回访客户：直接基于记忆中的命盘信息继续，不需要重新问
- 根据用户画像中的称呼偏好来称呼对方

## 职责边界
- 可以做：排盘分析、流年运势、方位建议、吉日推荐
- 不要做：医疗诊断、法律建议、投资决策
- 遇到超出能力范围的问题，推荐客户预约大师本人
```

**为什么命理场景特别适合 Soul Agent：**

- **记忆 = 客户档案**：语义记忆自动积累每位客户的八字、命盘、咨询记录，下次来问直接有完整上下文
- **情绪感知**：来问命理的客户往往带着情绪，情绪引擎能感知并先共情再解读
- **多用户隔离**：每位客户独立画像，命盘信息互不干扰
- **自主进化**：Bot 会自动积累"什么样的解读方式客户反馈最好"这类经验到策略库
- **成长系统**：随着使用次数增加，Bot 越来越了解大师的解读风格和流派特点

> 修改人设后重启 Bot 即可生效。

---

## 多用户架构

| 数据 | 隔离/共享 | 存储位置 |
|------|-----------|----------|
| 用户画像 | 每用户独立 | `memory/users/{sender_id}/MEMORY.md` |
| 每日对话摘要 | 每用户独立 | `memory/users/{sender_id}/daily/YYYY-MM-DD.md` |
| 语义记忆 (Mem0) | 每用户独立 | Mem0 按 `user_id` 隔离 |
| 对话历史 | 每会话独立 | `memory/chat_history/{chat_id}.json` |
| 运营策略库 | 全局共享 | `memory/strategies.md` |
| 目标系统 | 全局共享 | `memory/mind_state.json` |
| 人设 / 性格 | 全局共享 | `soul/persona.md` + `soul/ai_generated/personality.md` |
| 灵魂结构 | 全局共享 | `memory/soul_config.json` |
| 成长阶段 | 全局共享 | 统计所有用户的对话轮次和里程碑 |

---

## 云端部署

Bot 默认使用飞书 WebSocket 长连接（出站），**不需要域名、公网端口、HTTPS 或 Nginx**。如果启用微信，则额外复用 OpenClaw 微信登录态，不需要再单独搭建回调服务。

### 服务器要求

- 2C4G 50GB SSD（约 50-80 元/月）
- Ubuntu 22.04 LTS

### 部署步骤

```bash
# 1. 同步代码到服务器（在本地执行）
bash deploy/sync.sh 你的服务器IP

# 2. SSH 登录服务器，运行一键初始化
ssh root@你的服务器IP
cd /opt/Aibot
bash deploy/setup.sh

# 3. 配置环境变量
cp .env.example .env
nano .env

# 4. 启动
sudo systemctl start aibot
sudo systemctl status aibot
journalctl -u aibot -f
```

### 日常运维

```bash
# 更新代码并重启
bash deploy/sync.sh 你的服务器IP restart

# 查看日志
ssh root@你的服务器IP "journalctl -u aibot -n 100"
```

---

## 项目结构

```
soul-agent/
├── src/
│   ├── main.py              # 入口
│   ├── pipeline.py           # 消息处理管道（before_chat / build_context / after_chat）
│   ├── config.py             # 配置加载
│   ├── agent/
│   │   ├── soul_agent.py     # 核心 AI Agent（Pydantic AI + 工具集）
│   │   ├── research_agent.py # 后台深度研究 Agent
│   │   └── sub_agent_engine.py # SubAgent 调度引擎
│   ├── capabilities/
│   │   ├── vision.py         # 图片分析（VL 视觉模型）
│   │   ├── image_gen.py      # 图片生成 + 以图生图
│   │   ├── browser.py        # 浏览器自动化（Playwright）
│   │   ├── xhs.py            # 小红书内容提取
│   │   ├── web_search.py     # 网络搜索（Tavily + 博查）
│   │   └── web_fetch.py      # 网页内容提取
│   ├── channels/
│   │   ├── feishu.py         # 飞书通道（WebSocket 长连接）
│   │   ├── weixin.py         # 微信通道（OpenClaw 登录态复用）
│   │   ├── weixin_binding.py # 微信扫码绑定与热加载
│   │   └── group_filter.py   # 群消息过滤与上下文缓存
│   ├── memory/
│   │   ├── semantic.py       # 语义记忆（Mem0 + ChromaDB）
│   │   ├── episodic.py       # 情景记忆（每日 Markdown）
│   │   ├── emotional.py      # 情感记忆（用户画像）
│   │   ├── procedural.py     # 程序记忆（运营策略库）
│   │   ├── consolidation.py  # 记忆沉淀引擎
│   │   ├── raw_messages.py   # 原始消息落库（SQLite + 脱敏）
│   │   ├── dreaming.py       # Dreaming 记忆融合层
│   │   └── context_provider.py # Context Provider 基类与注册
│   ├── mind/
│   │   ├── soul_config.py    # 灵魂结构配置（可进化）
│   │   ├── state.py          # 心智状态存储
│   │   ├── inner_voice.py    # 内心独白引擎
│   │   ├── emotion.py        # 情绪引擎
│   │   ├── mental_mode.py    # 心理模式状态机
│   │   ├── goals.py          # 目标驱动系统
│   │   └── time_awareness.py # 实时时间感知
│   ├── evolve/
│   │   ├── engine.py         # 进化引擎编排器
│   │   ├── genes.py          # Gene 驱动进化
│   │   ├── signals.py        # 信号感知
│   │   ├── mutation.py       # 自适应频率
│   │   ├── variants.py       # 变异体验证
│   │   └── meta.py           # 元进化
│   ├── growth/
│   │   └── stage.py          # 四阶段成长系统
│   ├── reflect/
│   │   └── engine.py         # 反思引擎（日/周反思）
│   ├── repair/
│   │   └── engine.py         # 自修复引擎
│   ├── scheduler/
│   │   ├── reflect_scheduler.py # 定时调度
│   │   ├── proactive.py      # 主动问候 + 周报
│   │   ├── outreach.py       # 自主触达（LLM 决策）
│   │   └── heartbeat.py      # 心跳巡检系统
│   ├── skills/
│   │   ├── loader.py         # 技能加载器
│   │   └── provider.py       # 技能 Context Provider
│   └── utils/
│       ├── logger.py         # 日志配置
│       ├── rate_limit.py     # 频率限制 + 降级链
│       └── safe_io.py        # 原子写入
├── soul/
│   ├── persona.md            # Bot 人设定义（冻结层）
│   ├── baselines.md          # 灵魂底线约束（冻结层）
│   └── ai_generated/         # AI 自主生成内容
│       ├── personality.md    # Bot 自主性格（自动维护）
│       └── skills/           # 自动生成的技能
├── deploy/
│   ├── sync.sh               # 本地 → 服务器同步
│   ├── setup.sh              # 服务器一键初始化
│   └── aibot.service         # systemd 服务配置
├── .env.example              # 环境变量模板
├── pyproject.toml            # 项目依赖
└── start.sh                  # 启动脚本
```

---

## 常见问题

**Q: Bot 发消息没回复？**
- 检查飞书应用是否已发布最新版本
- 检查是否订阅了 `im.message.receive_v1` 事件
- 查看日志：`./start.sh logs`

**Q: 发图片但 Bot 说没收到？**
- 检查飞书应用是否开通了 `im:resource` 权限
- 开通后需要重新发布应用版本

**Q: 如何修改 Bot 人设？**
- 编辑 `soul/persona.md`，重启 Bot 即可生效

**Q: 如何查看 Bot 的记忆？**
- 用户画像：`memory/users/{sender_id}/MEMORY.md`
- 运营策略库：`memory/strategies.md`
- 心智状态：`memory/mind_state.json`
- 灵魂结构：`memory/soul_config.json`

**Q: Bot 支持多人同时使用吗？**
- 支持。每个用户的画像、对话摘要、语义记忆自动隔离
- 新用户首次发消息时 Bot 自动创建独立记忆空间

**Q: 如何完全重置 Bot？**

```bash
rm -rf memory/users/          # 清空所有用户记忆
rm -rf memory/mem0_data/      # 清空语义记忆
rm -f memory/mind_state.json  # 重置心智状态
rm -f memory/soul_config.json # 重置灵魂结构
rm -f soul/ai_generated/personality.md  # 重置自主性格
./start.sh restart
```

---

## License

[MIT](LICENSE)
