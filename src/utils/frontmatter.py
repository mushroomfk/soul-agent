"""
YAML Frontmatter 工具
为 AI 生成的 Markdown 文件注入元数据头（来源、时间、置信度等），
实现 Karpathy Wiki 模式中"每条知识可溯源"的要求。

示例输出：
---
type: reflection
generator: reflect_engine
date: 2026-04-01
sources: [memory/users/ou_xxx/daily/2026-04-01.md]
confidence: 0.8
---
（正文 Markdown）
"""

from __future__ import annotations

import re
from datetime import date, datetime


# ── frontmatter 读写 ──────────────────────────

def build_frontmatter(
    *,
    doc_type: str,
    generator: str,
    sources: list[str] | None = None,
    confidence: float | None = None,
    extra: dict | None = None,
) -> str:
    """
    构建 YAML frontmatter 字符串（含首尾 ---）。

    参数:
        doc_type: 文档类型（reflection / strategy / personality_trait / skill / heartbeat / lint / index）
        generator: 生成来源模块名（reflect_engine / evolve_engine / heartbeat 等）
        sources: 引用的源文件路径列表（相对于项目根目录）
        confidence: 内容置信度 0~1（可选）
        extra: 额外元数据字典（可选）
    """
    today = date.today().isoformat()
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    lines = ["---"]
    lines.append(f"type: {doc_type}")
    lines.append(f"generator: {generator}")
    lines.append(f"date: {today}")
    lines.append(f"updated: {now}")

    if sources:
        if len(sources) == 1:
            lines.append(f"sources: [{sources[0]}]")
        else:
            lines.append("sources:")
            for s in sources:
                lines.append(f"  - {s}")

    if confidence is not None:
        lines.append(f"confidence: {confidence}")

    if extra:
        for k, v in extra.items():
            lines.append(f"{k}: {v}")

    lines.append("---")
    return "\n".join(lines) + "\n\n"


def strip_frontmatter(text: str) -> str:
    """移除 Markdown 文件开头的 YAML frontmatter（如果有）"""
    return re.sub(r"\A---\n.*?\n---\n*", "", text, count=1, flags=re.DOTALL)


def parse_frontmatter(text: str) -> dict:
    """
    解析 Markdown 文件开头的 YAML frontmatter，返回字典。
    仅处理简单 key: value 和 key: [list] 格式，不依赖 PyYAML。
    """
    match = re.match(r"\A---\n(.*?)\n---", text, re.DOTALL)
    if not match:
        return {}

    meta: dict = {}
    current_key: str | None = None
    current_list: list[str] | None = None

    for line in match.group(1).splitlines():
        # 列表子项
        if line.startswith("  - ") and current_key:
            if current_list is None:
                current_list = []
            current_list.append(line.strip("- ").strip())
            continue

        # 保存前一个列表
        if current_key and current_list is not None:
            meta[current_key] = current_list
            current_list = None
            current_key = None

        # key: value 行
        if ": " in line:
            key, value = line.split(": ", 1)
            key = key.strip()
            value = value.strip()
            # 内联列表 [a, b, c]
            if value.startswith("[") and value.endswith("]"):
                meta[key] = [v.strip() for v in value[1:-1].split(",")]
            elif value == "":
                current_key = key
            else:
                # 尝试转数值
                try:
                    meta[key] = float(value) if "." in value else int(value)
                except ValueError:
                    meta[key] = value

    # 尾部列表
    if current_key and current_list is not None:
        meta[current_key] = current_list

    return meta


def inject_frontmatter(text: str, **kwargs) -> str:
    """
    向 Markdown 文本注入 frontmatter。
    如已有 frontmatter 则先移除再重新注入。
    kwargs 直接传给 build_frontmatter。
    """
    body = strip_frontmatter(text)
    header = build_frontmatter(**kwargs)
    return header + body
