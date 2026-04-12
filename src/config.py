"""
统一配置管理
从 .env 文件读取所有配置，提供类型化的访问接口。
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent
MEMORY_DIR = PROJECT_ROOT / "memory"
GROUPS_DIR = MEMORY_DIR / "groups"  # 群聊记忆根目录
SOUL_DIR = PROJECT_ROOT / "soul"
AI_GENERATED_DIR = SOUL_DIR / "ai_generated"  # AI 生成内容（personality、skills、heartbeat）
SKILLS_DIR = AI_GENERATED_DIR / "skills"

# 加载 .env
load_dotenv(PROJECT_ROOT / ".env")


class LLMConfig:
    """LLM 配置（七牛云 AI API，兼容 OpenAI 格式）"""
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_base_url: str = os.getenv("OPENAI_BASE_URL", "https://api.qnaigc.com/v1")

    # 核心对话 + Reflect 反思 + 内容策划（陪伴感 + 文案创意 + 人设一致性最强）
    chat_model: str = os.getenv("CHAT_MODEL", "claude-4.6-opus")
    # 浏览器 Agent（工具调用和结构化推理强）
    browser_model: str = os.getenv("BROWSER_MODEL", "openai/gpt-5.3-codex")
    # Mem0 事实提取（中文提取，用性价比高的模型）
    mem0_model: str = os.getenv("MEM0_MODEL", "qwen3-max-2026-01-23")
    # 图片/截图分析（VL 视觉语言模型）
    vision_model: str = os.getenv("VISION_MODEL", "qwen2.5-vl-72b-instruct")
    # 视频理解（多模态大模型，支持 text+image+video 输入）
    video_model: str = os.getenv("VIDEO_MODEL", "doubao-seed-2.0-pro")
    # 图片生成（封面参考图等）
    image_gen_model: str = os.getenv("IMAGE_GEN_MODEL", "gemini-3.0-pro-image-preview")
    # Embedding 向量化（本地模型，中文语义搜索，零 API 成本）
    embedding_model: str = os.getenv("EMBEDDING_MODEL", "BAAI/bge-base-zh-v1.5")
    # 心智引擎（内心独白，走豆包 RPM 池，与 chat_fallback 的 minimax 池隔离）
    mind_model: str = os.getenv("MIND_MODEL", "doubao-seed-2.0-pro")
    # 核心对话 429 降级备选（当 chat_model 触发限流时自动切换，独立 RPM 池不加重其他模型压力）
    # MiniMax 中文角色扮演强项，人设还原优于 gpt-5-pro
    chat_fallback_model: str = os.getenv("CHAT_FALLBACK_MODEL", "minimax/minimax-m2.5")
    # 轻量辅助任务（记忆判断、日摘要、进化决策等，分散 RPM 压力到 gemini 池）
    aux_model: str = os.getenv("AUX_MODEL", "gemini-3.0-pro-preview")
    # 高频 JSON 提取（情绪更新、群过滤、工具选择等，需 JSON 遵从性好 + 独立 RPM 池）
    json_model: str = os.getenv("JSON_MODEL", "z-ai/glm-4.7")
    # 探索任务（SubAgent 多轮 agent loop + 工具调用，独立 RPM 池避免与主对话/辅助抢额度）
    explore_model: str = os.getenv("EXPLORE_MODEL", "moonshotai/kimi-k2.5")

    @property
    def chat_fallback_chain(self) -> list[str]:
        """
        核心对话降级链（按优先级排序，跨独立 RPM 池）。
        chat_model(claude) 失败后依次尝试，保障对话不中断。
        """
        candidates = [
            "minimax/minimax-m2.5",            # MiniMax 池，中文角色扮演强
            "openai/gpt-5-pro",               # OpenAI 池，综合能力强
            "z-ai/glm-5",                      # GLM 池，中文原生
        ]
        # 排除与 chat_model / chat_fallback_model 相同的模型
        exclude = {self.chat_model, self.chat_fallback_model}
        chain = [self.chat_fallback_model]  # chat_fallback_model 排第一
        for m in candidates:
            if m not in exclude:
                chain.append(m)
                exclude.add(m)
        return chain

    @property
    def json_fallback_chain(self) -> list[str]:
        """
        JSON 提取任务的降级链（按优先级排序，跨多个独立 RPM 池）。
        json_model 失败后依次尝试，直到成功。每个模型走不同 RPM 池，互不干扰。
        排序策略：快+稳的在前，慢但可靠的在后，deepseek-r1 作为终极兜底。
        """
        candidates = [
            "qwen3-max-preview",              # Qwen 池，1.1s，JSON OK
            "gemini-3.0-flash-preview",        # Gemini 池，1.9s，JSON OK
            "minimax/minimax-m2.5",            # MiniMax 池，3.3s，JSON OK
            "moonshotai/kimi-k2.5",            # Moonshot 池，3.5s，JSON OK
            "doubao-seed-2.0-pro",             # 豆包池，4.7s，JSON OK
            "deepseek-r1",                     # DeepSeek 池，29s，JSON OK（推理模型，终极兜底）
        ]
        # 排除与 json_model 相同的模型
        return [m for m in candidates if m != self.json_model]

    # 兼容旧引用
    @property
    def openai_model(self) -> str:
        return self.chat_model


class FeishuConfig:
    """飞书配置"""
    app_id: str = os.getenv("FEISHU_APP_ID", "")
    app_secret: str = os.getenv("FEISHU_APP_SECRET", "")


class ChannelConfig:
    """通道开关配置（逗号分隔）"""
    channels: str = os.getenv("BOT_CHANNELS", "feishu")

    @property
    def enabled_channels(self) -> list[str]:
        names: list[str] = []
        for raw in self.channels.split(","):
            name = raw.strip().lower()
            if name and name not in names:
                names.append(name)
        return names or ["feishu"]


class WeixinConfig:
    """微信通道配置（复用 OpenClaw 微信登录态）"""
    # OpenClaw 状态目录，默认 ~/.openclaw
    state_dir: Path = Path(
        os.getenv("WEIXIN_STATE_DIR", str(Path.home() / ".openclaw"))
    ).expanduser()
    # 多账号（逗号分隔）；配置后优先生效
    account_ids: str = os.getenv("WEIXIN_ACCOUNT_IDS", "").strip()
    # 指定账号 ID（不填则取 accounts.json 第一个）
    account_id: str = os.getenv("WEIXIN_ACCOUNT_ID", "").strip()
    # 覆盖接口地址（不填则用账号文件中的 baseUrl）
    base_url: str = os.getenv("WEIXIN_BASE_URL", "").strip()
    # getupdates 长轮询超时（毫秒）
    poll_timeout_ms: int = int(os.getenv("WEIXIN_POLL_TIMEOUT_MS", "35000"))
    # 普通 API 超时（毫秒）
    api_timeout_ms: int = int(os.getenv("WEIXIN_API_TIMEOUT_MS", "15000"))
    # 收消息去重窗口
    dedupe_size: int = int(os.getenv("WEIXIN_DEDUPE_SIZE", "500"))

    @property
    def configured_account_ids(self) -> list[str]:
        ids: list[str] = []
        if self.account_ids:
            for raw in self.account_ids.split(","):
                v = raw.strip()
                if v and v not in ids:
                    ids.append(v)
        if self.account_id and self.account_id not in ids:
            ids.append(self.account_id)
        return ids


class BrowserConfig:
    """浏览器配置（参考 OpenClaw 的 profile 管理）"""
    chrome_debug_port: int = int(os.getenv("CHROME_DEBUG_PORT", "9222"))
    headless: bool = os.getenv("BROWSER_HEADLESS", "true").lower() == "true"
    # managed: 自动启动 Chromium | cdp: 连接已运行的 Chrome
    mode: str = os.getenv("BROWSER_MODE", "managed")
    # AI Agent 最大操作步数（防止无限循环）
    max_steps: int = int(os.getenv("BROWSER_MAX_STEPS", "15"))
    # 浏览器空闲超时（秒），超时自动关闭释放内存
    idle_timeout: int = int(os.getenv("BROWSER_IDLE_TIMEOUT", "300"))
    # 人工辅助登录等待超时（秒，QR 码一般 120 秒有效）
    login_timeout: int = int(os.getenv("BROWSER_LOGIN_TIMEOUT", "120"))
    # session 文件存储路径（含登录 cookie，不提交 git）
    session_dir: Path = MEMORY_DIR / "browser_sessions"
    # Chromium 可执行文件路径（云服务器可设 BROWSER_EXECUTABLE_PATH 跳过搜索，加快启动）
    executable_path: str | None = os.getenv("BROWSER_EXECUTABLE_PATH") or None
    # XHS-Downloader API 地址（独立部署，仅监听本地）
    xhs_api_url: str = os.getenv("XHS_API_URL", "http://127.0.0.1:5556")
    # 住宅代理 API（天启HTTP提取接口完整URL，不配置则直连）
    proxy_api: str | None = os.getenv("BROWSER_PROXY_API") or None


class MemoryConfig:
    """记忆配置"""
    user_id: str = os.getenv("MEM0_USER_ID", "default_user")
    daily_dir: Path = MEMORY_DIR / "daily"
    memory_file: Path = MEMORY_DIR / "MEMORY.md"
    strategies_file: Path = MEMORY_DIR / "strategies.md"
    # 公共策略库（脱敏后的通用洞察，对所有用户可见）
    strategies_public_file: Path = MEMORY_DIR / "strategies_public.md"
    # Mem0 本地存储目录（本地模式无需 API Key）
    mem0_storage_path: Path = MEMORY_DIR / "mem0_data"
    # 多用户目录
    users_dir: Path = MEMORY_DIR / "users"


class DreamingConfig:
    """Dreaming 接入配置"""
    enabled: bool = os.getenv("DREAMING_ENABLED", "true").lower() == "true"
    root_dir: Path = Path(
        os.getenv("DREAMING_ROOT", str(MEMORY_DIR / "dreaming"))
    ).expanduser()
    model: str = os.getenv("DREAMING_MODEL", "").strip()
    timezone: str = os.getenv("DREAMING_TIMEZONE", "Asia/Shanghai").strip()
    live_query_cooldown_seconds: int = int(os.getenv("DREAMING_QUERY_COOLDOWN_SECONDS", "300"))
    promote_limit: int = int(os.getenv("DREAMING_PROMOTE_LIMIT", "10"))
    source_window_days: int = int(os.getenv("DREAMING_SOURCE_WINDOW_DAYS", "45"))
    active_user_lookback_days: int = int(os.getenv("DREAMING_ACTIVE_USER_LOOKBACK_DAYS", "14"))
    report_retention_days: int = int(os.getenv("DREAMING_REPORT_RETENTION_DAYS", "45"))
    nightly_max_users_per_run: int = int(os.getenv("DREAMING_NIGHTLY_MAX_USERS_PER_RUN", "0"))
    foreground_quiet_seconds: int = int(os.getenv("DREAMING_FOREGROUND_QUIET_SECONDS", "120"))
    nightly_max_runtime_seconds: int = int(os.getenv("DREAMING_NIGHTLY_MAX_RUNTIME_SECONDS", "1200"))
    nightly_inter_user_delay_seconds: float = float(
        os.getenv("DREAMING_NIGHTLY_INTER_USER_DELAY_SECONDS", "0.5")
    )
    nightly_fairness_skip_bonus: int = int(
        os.getenv("DREAMING_NIGHTLY_FAIRNESS_SKIP_BONUS", "120")
    )
    nightly_fairness_max_bonus: int = int(
        os.getenv("DREAMING_NIGHTLY_FAIRNESS_MAX_BONUS", "480")
    )
    summary_max_chars: int = int(os.getenv("DREAMING_SUMMARY_MAX_CHARS", "1200"))
    summary_llm_enabled: bool = os.getenv(
        "DREAMING_SUMMARY_LLM_ENABLED", "true"
    ).lower() == "true"
    summary_model: str = os.getenv("DREAMING_SUMMARY_MODEL", "").strip()
    merge_enabled: bool = os.getenv("DREAMING_MERGE_ENABLED", "true").lower() == "true"
    merge_model: str = os.getenv("DREAMING_MERGE_MODEL", "").strip()
    merge_max_candidates: int = int(os.getenv("DREAMING_MERGE_MAX_CANDIDATES", "3"))
    merge_confidence_threshold: float = float(
        os.getenv("DREAMING_MERGE_CONFIDENCE_THRESHOLD", "0.75")
    )
    merge_importance_threshold: float = float(
        os.getenv("DREAMING_MERGE_IMPORTANCE_THRESHOLD", "0.6")
    )
    merge_repeat_min_observed_days: int = int(
        os.getenv("DREAMING_MERGE_REPEAT_MIN_OBSERVED_DAYS", "2")
    )
    merge_repeat_confidence_threshold: float = float(
        os.getenv("DREAMING_MERGE_REPEAT_CONFIDENCE_THRESHOLD", "0.55")
    )
    merge_queue_max_items: int = int(os.getenv("DREAMING_MERGE_QUEUE_MAX_ITEMS", "200"))


# 主用户 sender_id，用于迁移兼容：Mem0 中沿用旧 user_id
PRIMARY_SENDER_ID: str = os.getenv(
    "PRIMARY_SENDER_ID", ""
)
PRIMARY_SENDER_IDS: tuple[str, ...] = tuple(
    dict.fromkeys(
        sender_id
        for sender_id in (
            [
                item.strip()
                for item in os.getenv("PRIMARY_SENDER_IDS", "").split(",")
                if item.strip()
            ]
            + ([PRIMARY_SENDER_ID] if PRIMARY_SENDER_ID.strip() else [])
        )
        if sender_id
    )
)


def is_primary_sender_id(sender_id: str) -> bool:
    """是否属于主控身份（支持多通道 sender_id 白名单）"""
    return (sender_id or "").strip() in PRIMARY_SENDER_IDS


def get_user_dir(sender_id: str) -> Path:
    """获取指定用户的专属目录，不存在则自动创建"""
    user_dir = MEMORY_DIR / "users" / sender_id
    user_dir.mkdir(parents=True, exist_ok=True)
    return user_dir


def get_mem0_user_id(sender_id: str) -> str:
    """
    将 sender_id 映射为 Mem0 的 user_id。
    主用户沿用旧的 "default_user" 以兼容已有 Mem0 数据，其他用户直接用 sender_id。
    """
    if is_primary_sender_id(sender_id):
        return MemoryConfig.user_id  # "default_user"
    return sender_id


def list_user_ids() -> list[str]:
    """扫描 memory/users/ 目录，返回所有已知用户 ID"""
    users_dir = MEMORY_DIR / "users"
    if not users_dir.exists():
        return []
    return [d.name for d in sorted(users_dir.iterdir()) if d.is_dir()]


def get_group_dir(chat_id: str) -> Path:
    """获取群聊记忆目录：memory/groups/{chat_id}/，不存在则自动创建"""
    d = GROUPS_DIR / chat_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_group_ids() -> list[str]:
    """扫描 memory/groups/ 目录，返回所有有记忆的群 ID"""
    if not GROUPS_DIR.exists():
        return []
    return [d.name for d in sorted(GROUPS_DIR.iterdir()) if d.is_dir()]


# 全局配置实例
llm_config = LLMConfig()
feishu_config = FeishuConfig()
channel_config = ChannelConfig()
weixin_config = WeixinConfig()
browser_config = BrowserConfig()
memory_config = MemoryConfig()
dreaming_config = DreamingConfig()


# ──────────────────────────────────────────────
# AsyncOpenAI 客户端复用（单例，避免每次调用创建新实例）
# ──────────────────────────────────────────────
_async_clients: dict[str, "AsyncOpenAI"] = {}


def get_async_llm_client(model: str | None = None) -> "AsyncOpenAI":
    """
    获取指定模型的 AsyncOpenAI 客户端（单例）。
    model 参数仅用于缓存键区分，不影响 base_url（所有模型走同一 API 网关）。
    """
    from openai import AsyncOpenAI

    key = model or "default"
    if key not in _async_clients:
        _async_clients[key] = AsyncOpenAI(
            api_key=llm_config.openai_api_key,
            base_url=llm_config.openai_base_url,
        )
    return _async_clients[key]


def load_soul_persona() -> str:
    """读取 Bot 人设提示词（persona.md 底座 + personality.md 自主性格）"""
    persona_path = SOUL_DIR / "persona.md"
    personality_path = AI_GENERATED_DIR / "personality.md"
    parts = []
    if persona_path.exists():
        parts.append(persona_path.read_text(encoding="utf-8").strip())
    else:
        parts.append("你叫Bot，是一只法斗犬，用户的搭子和伙伴。")
    # 合并自主形成的性格特质（若文件存在且有实质内容）
    if personality_path.exists():
        personality = personality_path.read_text(encoding="utf-8").strip()
        # 移除 frontmatter 元数据（不注入对话 prompt）
        from src.utils.frontmatter import strip_frontmatter
        personality = strip_frontmatter(personality).strip()
        # 跳过只有标题、section 头和"暂无"占位的纯空模板
        import re as _re
        _stripped = _re.sub(r"#+ .+", "", personality)  # 移除所有 markdown 标题
        _stripped = _stripped.replace("（暂无，等 Bot 自己发现）", "").replace("暂无", "")
        _stripped = _re.sub(r"[>\s\-\n]", "", _stripped)  # 移除引用行、空白、列表符
        if personality and _stripped:
            parts.append("\n\n---\n\n" + personality)
    return "\n".join(parts)
