"""
鲁棒 JSON 解析：从 LLM 输出中提取 JSON 对象或数组。

LLM 经常返回非标准格式：
- markdown 代码块包裹: ```json\n{...}\n```
- 前后有解释文字: "好的，这是结果：{...} 希望对你有帮助"
- 多余换行、注释等

统一入口 extract_json_from_llm()，替代各模块分散的 re.search + json.loads。
"""

from __future__ import annotations

import json
import re
from typing import Any


def extract_json_from_llm(text: str) -> Any | None:
    """
    从 LLM 返回的文本中提取 JSON 对象或数组。

    解析优先级：
    1. 整段文本直接 json.loads（最快路径）
    2. 去掉 markdown 代码块标记后 json.loads
    3. 正则提取第一个 {...} 或 [...]

    参数:
        text: LLM 返回的原始文本

    返回:
        解析后的 dict/list，解析失败返回 None
    """
    if not text or not text.strip():
        return None

    text = text.strip()

    # 快速路径：直接解析
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        pass

    # 去掉 markdown 代码块包裹: ```json ... ``` 或 ``` ... ```
    stripped = _strip_markdown_code_block(text)
    if stripped != text:
        try:
            return json.loads(stripped)
        except (json.JSONDecodeError, ValueError):
            pass

    # 正则提取：优先找 {...}，其次 [...]
    result = _extract_by_bracket(text, "{", "}")
    if result is not None:
        return result

    result = _extract_by_bracket(text, "[", "]")
    if result is not None:
        return result

    return None


def _strip_markdown_code_block(text: str) -> str:
    """
    去掉 markdown 代码块标记。
    匹配 ```json\n...\n``` 或 ```\n...\n``` 等格式。
    """
    # 匹配 ```xxx\n ... \n```（可能有语言标记如 json）
    m = re.search(r"```\w*\s*\n?(.*?)```", text, re.DOTALL)
    if m:
        return m.group(1).strip()
    return text


def _extract_by_bracket(text: str, open_b: str, close_b: str) -> Any | None:
    """
    从文本中提取第一个配对的括号内容（支持嵌套）。
    使用括号计数法代替正则，更可靠地处理嵌套结构。
    """
    start = text.find(open_b)
    if start == -1:
        return None

    depth = 0
    in_string = False
    escape = False

    for i in range(start, len(text)):
        ch = text[i]

        if escape:
            escape = False
            continue

        if ch == "\\":
            escape = True
            continue

        if ch == '"':
            in_string = not in_string
            continue

        if in_string:
            continue

        if ch == open_b:
            depth += 1
        elif ch == close_b:
            depth -= 1
            if depth == 0:
                candidate = text[start:i + 1]
                try:
                    return json.loads(candidate)
                except (json.JSONDecodeError, ValueError):
                    # 本段配对失败，继续找下一段
                    return None

    return None
