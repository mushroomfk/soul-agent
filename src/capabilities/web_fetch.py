"""
网页内容提取能力
双引擎架构：httpx + readability 本地提取（快速、零成本）→ Jina Reader 降级（JS 渲染、PDF 支持）。
本地提取后通过多维度质量评估，评分低于阈值时自动 fallback 到 Jina Reader。
"""

from __future__ import annotations

import html
import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from src.utils.logger import logger

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7_2) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_REDIRECTS = 5
DEFAULT_MAX_CHARS = 30000

# ── 质量评估常量 ──────────────────────────────────────────
QUALITY_THRESHOLD = 0.4          # 低于此分数触发 Jina 降级
MIN_CONTENT_LENGTH = 80          # 正文低于此字数视为"几乎无内容"
GOOD_CONTENT_LENGTH = 500        # 达到此字数内容长度维度满分
NOISE_KEYWORDS_LIMIT = 0.3      # 噪声关键词占比超过此值扣分

# Jina Reader 配置
JINA_READER_PREFIX = "https://r.jina.ai/"
JINA_TIMEOUT = 25.0             # Jina 平均延迟 ~7.9s，给足余量
JINA_API_KEY = os.getenv("JINA_API_KEY", "")  # 可选，有则提速

# 已知需要 JS 渲染的站点（直接跳过本地提取，走 Jina）
JS_HEAVY_DOMAINS = frozenset({
    "twitter.com", "x.com",
    "instagram.com",
    "threads.net",
    "linkedin.com",
    "facebook.com",
    "notion.so",
    "docs.google.com",
    "medium.com",       # 强反爬
})

# 错误特征正则：匹配反爬页面、验证码、登录墙等
_ERROR_PATTERNS = [
    re.compile(r"(access\s+denied|403\s+forbidden)", re.I),
    re.compile(r"(please\s+verify|captcha|验证码|人机验证|安全验证)", re.I),
    re.compile(r"(请登录|login\s+required|sign\s+in\s+to\s+continue)", re.I),
    re.compile(r"(cloudflare|just\s+a\s+moment|checking\s+your\s+browser)", re.I),
    re.compile(r"(too\s+many\s+requests|rate\s+limit|请求过于频繁)", re.I),
    re.compile(r"(page\s+not\s+found|404\s+error|页面不存在)", re.I),
    re.compile(r"(enable\s+javascript|需要启用\s*javascript)", re.I),
]

# 噪声关键词：导航、版权、Cookie 提示等模板文本
_NOISE_KEYWORDS = [
    "cookie", "privacy policy", "terms of service", "copyright",
    "all rights reserved", "subscribe", "newsletter", "sign up",
    "powered by", "follow us", "share this", "related articles",
    "隐私政策", "用户协议", "版权所有", "关注我们", "分享到",
]


# ── 质量评估数据结构 ──────────────────────────────────────────
@dataclass
class QualityScore:
    """多维度内容质量评估结果"""
    length_score: float = 0.0       # 内容长度得分 (0-1)，权重 30%
    noise_score: float = 0.0        # 信噪比得分 (0-1)，权重 25%
    error_score: float = 0.0        # 错误特征得分 (0-1)，权重 20%
    structure_score: float = 0.0    # 结构完整性得分 (0-1)，权重 15%
    encoding_score: float = 0.0     # 编码质量得分 (0-1)，权重 10%

    @property
    def total(self) -> float:
        """
        加权综合得分，含一票否决机制：
        - 内容极短 (length_score < 0.15) → 总分上限 0.25
        - 编码严重损坏 (encoding_score == 0) → 总分上限 0.20
        - 命中 2+ 错误特征 (error_score == 0) → 总分上限 0.15
        """
        raw = (
            self.length_score * 0.30
            + self.noise_score * 0.25
            + self.error_score * 0.20
            + self.structure_score * 0.15
            + self.encoding_score * 0.10
        )
        # 一票否决：任一关键维度极差时压低总分
        if self.error_score == 0:
            raw = min(raw, 0.15)
        if self.encoding_score == 0:
            raw = min(raw, 0.20)
        if self.length_score < 0.15:
            raw = min(raw, 0.25)
        # 联合否决：有错误特征 + 内容短 = 大概率是反爬/空壳页
        if self.error_score <= 0.3 and self.length_score < 0.5:
            raw = min(raw, 0.30)
        # 联合否决：高噪声 + 无结构 = 纯模板页
        if self.noise_score < 0.5 and self.structure_score < 0.5:
            raw = min(raw, 0.30)
        return raw

    @property
    def reason(self) -> str:
        """返回最差维度的说明，用于日志"""
        dims = [
            ("内容太短", self.length_score),
            ("噪声过多", self.noise_score),
            ("检测到反爬/错误页", self.error_score),
            ("缺少正文结构", self.structure_score),
            ("编码异常", self.encoding_score),
        ]
        worst = min(dims, key=lambda x: x[1])
        return worst[0]


def assess_quality(text: str) -> QualityScore:
    """
    对提取的文本进行多维度质量评估（纯规则，毫秒级）。

    评估维度：
    1. 内容长度 (30%): 正文字数是否充足
    2. 信噪比 (25%): 有意义内容占比（去除导航/版权等模板文本）
    3. 错误特征 (20%): 是否命中反爬页面、验证码、登录墙等模式
    4. 结构完整性 (15%): 是否有标题、段落等正文结构
    5. 编码质量 (10%): 是否存在乱码、不可读字符
    """
    score = QualityScore()

    if not text or not text.strip():
        return score  # 全零

    clean = text.strip()
    length = len(clean)

    # ── 1. 内容长度 ──
    if length >= GOOD_CONTENT_LENGTH:
        score.length_score = 1.0
    elif length >= MIN_CONTENT_LENGTH:
        # 80 ~ 500 之间线性插值
        score.length_score = (length - MIN_CONTENT_LENGTH) / (GOOD_CONTENT_LENGTH - MIN_CONTENT_LENGTH)
    else:
        score.length_score = length / MIN_CONTENT_LENGTH * 0.3  # 极短内容最多 0.3

    # ── 2. 信噪比 ──
    words = clean.lower()
    noise_hits = sum(1 for kw in _NOISE_KEYWORDS if kw in words)
    noise_ratio = noise_hits / max(len(_NOISE_KEYWORDS), 1)
    if noise_ratio > NOISE_KEYWORDS_LIMIT:
        score.noise_score = 0.2  # 噪声过多
    elif noise_ratio > 0.15:
        score.noise_score = 0.6
    else:
        score.noise_score = 1.0

    # 补充检查：有效行数占比（过滤掉纯空行和极短行）
    lines = clean.split("\n")
    meaningful_lines = [l for l in lines if len(l.strip()) > 10]
    if lines:
        line_ratio = len(meaningful_lines) / len(lines)
        # 和关键词噪声取平均
        score.noise_score = (score.noise_score + min(line_ratio * 1.2, 1.0)) / 2

    # ── 3. 错误特征 ──
    error_hits = sum(1 for pat in _ERROR_PATTERNS if pat.search(clean[:2000]))
    if error_hits >= 2:
        score.error_score = 0.0  # 多个错误特征 = 几乎确定是错误页
    elif error_hits == 1:
        score.error_score = 0.3  # 单个可能是误判，给一点分
    else:
        score.error_score = 1.0

    # ── 4. 结构完整性 ──
    has_title = bool(re.search(r"^#\s+.+", clean, re.M))  # Markdown 标题
    has_paragraphs = len(re.findall(r"\n\n", clean)) >= 2  # 至少 2 个段落分隔
    has_long_sentence = any(len(l.strip()) > 50 for l in lines)  # 有完整句子
    structure_points = sum([has_title, has_paragraphs, has_long_sentence])
    score.structure_score = structure_points / 3.0

    # ── 5. 编码质量 ──
    # 检测不可读字符占比（乱码、二进制残留、替换字符等）
    garbled_count = len(re.findall(r"[\ufffd\x00-\x08\x0e-\x1f]", clean))
    garbled_ratio = garbled_count / max(length, 1)
    if garbled_ratio > 0.05:
        score.encoding_score = 0.0
    elif garbled_ratio > 0.01:
        score.encoding_score = 0.5
    else:
        score.encoding_score = 1.0

    return score


def _is_js_heavy_domain(url: str) -> bool:
    """判断 URL 是否属于已知需要 JS 渲染的站点"""
    try:
        domain = urlparse(url).netloc.lower()
        # 移除 www. 前缀后匹配
        domain_clean = domain.removeprefix("www.")
        return domain_clean in JS_HEAVY_DOMAINS
    except Exception:
        return False


# ── HTML 处理工具函数 ──────────────────────────────────────────

def _strip_tags(text: str) -> str:
    """移除 HTML 标签并解码实体"""
    text = re.sub(r"<script[\s\S]*?</script>", "", text, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", "", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def _normalize(text: str) -> str:
    """规范化空白字符"""
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _validate_url(url: str) -> tuple[bool, str]:
    """验证 URL 合法性"""
    try:
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            return False, f"仅支持 http/https，当前: '{p.scheme or 'none'}'"
        if not p.netloc:
            return False, "缺少域名"
        return True, ""
    except Exception as e:
        return False, str(e)


def _extract_html(raw_html: str) -> str:
    """从 HTML 中提取正文内容"""
    try:
        from readability import Document
        doc = Document(raw_html)
        title = doc.title() or ""
        content = _strip_tags(doc.summary())
        content = _normalize(content)
        if title:
            return f"# {title}\n\n{content}"
        return content
    except ImportError:
        logger.warning("readability 未安装，使用简单提取。pip install readability-lxml")
        return _simple_extract(raw_html)
    except Exception:
        return _simple_extract(raw_html)


def _simple_extract(raw_html: str) -> str:
    """简单 HTML 文本提取（readability 不可用时的降级方案）"""
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.I | re.S)
    title = html.unescape(title_match.group(1).strip()) if title_match else ""

    text = re.sub(r"<script[\s\S]*?</script>", "", raw_html, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", "", text, flags=re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</p>", "\n\n", text, flags=re.I)
    text = re.sub(r"</div>", "\n", text, flags=re.I)
    text = re.sub(r"</h[1-6]>", "\n\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = _normalize(text)

    if title:
        return f"# {title}\n\n{text}"
    return text


def _truncate(text: str, max_chars: int, url: str, source_type: str) -> str:
    """截断文本并添加元信息"""
    logger.info(f"网页提取完成 [{source_type}]: {url} → {len(text)} 字")
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n\n... (已截断，原文 {len(text)} 字)"
    return text


# ── Jina Reader 引擎 ──────────────────────────────────────────

async def _fetch_via_jina(url: str, max_chars: int) -> str | None:
    """
    通过 Jina Reader API 抓取网页内容（Markdown 格式）。
    支持 JS 渲染页面、PDF 等本地 httpx 无法处理的场景。
    返回 None 表示 Jina 也失败了。
    """
    jina_url = f"{JINA_READER_PREFIX}{url}"
    headers = {
        "Accept": "text/markdown",
        "X-Return-Format": "markdown",
    }
    if JINA_API_KEY:
        headers["Authorization"] = f"Bearer {JINA_API_KEY}"

    try:
        async with httpx.AsyncClient(timeout=JINA_TIMEOUT) as client:
            resp = await client.get(jina_url, headers=headers)
            if resp.status_code == 200:
                text = resp.text.strip()
                if text:
                    return _truncate(text, max_chars, url, "jina")
                logger.warning(f"Jina Reader 返回空内容: {url}")
                return None
            # 451 = 目标站反爬拒绝，Jina 也绕不过
            logger.warning(f"Jina Reader HTTP {resp.status_code}: {url}")
            return None
    except httpx.TimeoutException:
        logger.warning(f"Jina Reader 超时: {url}")
        return None
    except Exception as e:
        logger.warning(f"Jina Reader 异常: {e}")
        return None


# ── 本地 httpx 引擎 ──────────────────────────────────────────

async def _fetch_local(url: str, max_chars: int) -> tuple[str, bool]:
    """
    本地 httpx + readability 提取（原有逻辑，快速、零成本）。

    Returns:
        (提取的文本, 是否需要质量评估)。JSON 内容和错误信息不需要质量评估。
    """
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            max_redirects=MAX_REDIRECTS,
            timeout=30.0,
        ) as client:
            response = await client.get(
                url,
                headers={"User-Agent": USER_AGENT},
            )
            response.raise_for_status()

        content_type = response.headers.get("content-type", "")

        # JSON 内容：结构化数据质量可信，跳过评估
        if "application/json" in content_type:
            text = json.dumps(response.json(), indent=2, ensure_ascii=False)
            return _truncate(text, max_chars, url, "json"), False

        # HTML 内容 → 用 readability 提取正文
        if "text/html" in content_type or response.text[:256].lower().startswith(("<!doctype", "<html")):
            text = _extract_html(response.text)
            return _truncate(text, max_chars, url, "html"), True

        # 纯文本
        text = response.text
        return _truncate(text, max_chars, url, "text"), True

    except httpx.HTTPStatusError as e:
        return f"HTTP 错误 {e.response.status_code}: {url}", False
    except httpx.TimeoutException:
        return f"请求超时: {url}", False
    except Exception as e:
        logger.error(f"网页抓取失败: {e}")
        return f"抓取失败: {e}", False


# ── 主入口：智能双引擎 ──────────────────────────────────────────

async def web_fetch(url: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """
    智能网页内容提取（双引擎架构）。

    流程：
    1. 检查是否属于已知 JS 重渲染站点 → 直接走 Jina Reader
    2. 本地 httpx + readability 快速提取
    3. 多维度质量评估（长度/信噪比/错误特征/结构/编码）
    4. 评分 ≥ 阈值 → 返回本地结果
    5. 评分 < 阈值 → 自动降级到 Jina Reader

    Args:
        url: 目标 URL
        max_chars: 最大返回字符数

    Returns:
        提取后的文本内容
    """
    is_valid, error = _validate_url(url)
    if not is_valid:
        return f"URL 无效: {error}"

    # 标记是否已经尝试过 Jina（避免同一次调用中重复请求 Jina）
    jina_attempted = False

    # ── 快速路径：已知 JS 重度站点直接走 Jina ──
    if _is_js_heavy_domain(url):
        logger.info(f"已知 JS 渲染站点，直接使用 Jina Reader: {url}")
        jina_result = await _fetch_via_jina(url, max_chars)
        jina_attempted = True
        if jina_result:
            return jina_result
        # Jina 也失败了，仍然尝试本地（可能拿到部分内容）
        logger.info(f"Jina 失败，降级到本地提取: {url}")

    # ── 本地提取 ──
    local_result, needs_assessment = await _fetch_local(url, max_chars)

    # 如果不需要质量评估（JSON 内容或已知错误），走快速路径
    if not needs_assessment:
        # 检查是否是错误信息，尝试 Jina 降级
        error_prefixes = ("HTTP 错误", "请求超时", "抓取失败")
        if not jina_attempted and any(local_result.startswith(p) for p in error_prefixes):
            logger.info(f"本地提取失败 ({local_result[:40]})，尝试 Jina Reader")
            jina_result = await _fetch_via_jina(url, max_chars)
            return jina_result if jina_result else local_result
        return local_result

    # ── 质量评估 ──
    score = assess_quality(local_result)
    total = score.total
    logger.info(
        f"质量评估: {url} → 总分 {total:.2f} "
        f"(长度={score.length_score:.1f} 噪声={score.noise_score:.1f} "
        f"错误={score.error_score:.1f} 结构={score.structure_score:.1f} "
        f"编码={score.encoding_score:.1f})"
    )

    if total >= QUALITY_THRESHOLD:
        return local_result

    # ── 质量不达标，降级到 Jina Reader ──
    if jina_attempted:
        # 前面 JS 快速路径已经试过 Jina 了，不再重复
        logger.info(f"质量评分 {total:.2f} < {QUALITY_THRESHOLD}，Jina 已尝试过，返回本地结果")
        return local_result

    logger.info(
        f"质量评分 {total:.2f} < {QUALITY_THRESHOLD}，原因: {score.reason}，"
        f"降级到 Jina Reader: {url}"
    )
    jina_result = await _fetch_via_jina(url, max_chars)
    if jina_result:
        # 评估 Jina 结果是否更好
        jina_score = assess_quality(jina_result)
        if jina_score.total > total:
            logger.info(f"Jina 结果更优: {jina_score.total:.2f} > {total:.2f}")
            return jina_result
        logger.info(f"Jina 结果未提升 ({jina_score.total:.2f})，返回本地结果")
        return local_result

    # Jina 完全失败，返回本地结果（总比没有好）
    return local_result
