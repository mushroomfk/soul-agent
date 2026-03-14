"""
网页搜索能力
优先使用 Tavily Search API（AI 摘要 + 结构化返回），
备选：博查 (Bocha) Web Search API（国产，延迟低）。
"""

from __future__ import annotations

import os

import httpx

from src.utils.logger import logger

# ── API 端点 ──────────────────────────────────

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
BOCHA_SEARCH_URL = "https://api.bochaai.com/v1/web-search"

# ── time_filter 参数映射 ──────────────────────

_TIME_TO_TAVILY_DAYS: dict[str, int] = {
    "week": 7,
    "month": 30,
    "semiyear": 180,
    "year": 365,
}

_TIME_TO_BOCHA_FRESHNESS: dict[str, str] = {
    "week": "7d",
    "month": "30d",
    "semiyear": "365d",  # 博查无半年选项，用年度近似
    "year": "365d",
}


async def web_search(
    query: str,
    count: int = 10,
    time_filter: str = "",
    site_filter: list[str] | None = None,
) -> str:
    """
    搜索网页，返回格式化的结果。
    优先 Tavily Search API，失败则降级到博查 Web Search。

    Args:
        query: 搜索关键词
        count: 返回结果数量（1-20）
        time_filter: 时间过滤 - week/month/semiyear/year
        site_filter: 站点过滤 - 限定搜索指定网站
    """
    # 优先：Tavily Search API
    tavily_key = os.getenv("TAVILY_API_KEY", "")
    if tavily_key:
        result = await _tavily_search(query, count, time_filter, site_filter, tavily_key)
        if result:
            return result

    # 降级：博查 Web Search API
    bocha_key = os.getenv("BOCHA_API_KEY", "")
    if bocha_key:
        result = await _bocha_search(query, count, time_filter, site_filter, bocha_key)
        if result:
            return result

    return f"搜索失败，未能获取「{query}」的结果。请检查 TAVILY_API_KEY 或 BOCHA_API_KEY 配置。"


async def _tavily_search(
    query: str,
    count: int,
    time_filter: str,
    site_filter: list[str] | None,
    api_key: str,
) -> str | None:
    """通过 Tavily Search API 搜索（主力）"""
    try:
        payload: dict = {
            "api_key": api_key,
            "query": query,
            "max_results": min(max(count, 1), 20),
            "search_depth": "basic",
            "include_answer": True,
        }

        if time_filter and time_filter in _TIME_TO_TAVILY_DAYS:
            payload["days"] = _TIME_TO_TAVILY_DAYS[time_filter]

        if site_filter:
            payload["include_domains"] = site_filter

        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                TAVILY_SEARCH_URL,
                json=payload,
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()
            data = response.json()

        results = data.get("results", [])
        answer = data.get("answer", "")

        if not results:
            return f"未找到关于「{query}」的搜索结果。"

        lines = [f"搜索结果：{query}（共 {len(results)} 条）\n"]

        # Tavily 独有的 AI 摘要，放在最前面供 LLM 快速理解
        if answer:
            lines.append(f"**AI 摘要**: {answer}\n")

        for i, item in enumerate(results, 1):
            title = item.get("title", "无标题")
            url = item.get("url", "")
            content = item.get("content", "")
            score = item.get("score", 0)
            pub_date = item.get("published_date", "")

            lines.append(f"{i}. **{title}**")
            lines.append(f"   链接: {url}")
            meta_parts = []
            if pub_date:
                meta_parts.append(pub_date)
            if score:
                meta_parts.append(f"相关度: {score:.2f}")
            if meta_parts:
                lines.append(f"   来源: {' | '.join(meta_parts)}")
            if content:
                lines.append(f"   {content[:200]}")
            lines.append("")

        logger.info(f"Tavily 搜索完成: '{query}' → {len(results)} 条结果")
        return "\n".join(lines)

    except Exception as e:
        logger.warning(f"Tavily 搜索失败: {type(e).__name__}: {e}")
        return None


async def _bocha_search(
    query: str,
    count: int,
    time_filter: str,
    site_filter: list[str] | None,
    api_key: str,
) -> str | None:
    """通过博查 Web Search API 搜索（降级备选）"""
    try:
        # 博查无 include_domains 参数，通过 site: 语法拼接到 query 近似实现
        effective_query = query
        if site_filter:
            site_clause = " ".join(f"site:{s}" for s in site_filter)
            effective_query = f"{query} {site_clause}"

        payload: dict = {
            "query": effective_query,
            "count": min(max(count, 1), 50),
        }

        if time_filter and time_filter in _TIME_TO_BOCHA_FRESHNESS:
            payload["freshness"] = _TIME_TO_BOCHA_FRESHNESS[time_filter]

        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                BOCHA_SEARCH_URL,
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
            )
            response.raise_for_status()
            data = response.json()

        # 博查响应结构：{ "code": 200, "data": { "webPages": { "value": [...] } } }
        web_pages = data.get("data", {}).get("webPages", {}).get("value", [])

        if not web_pages:
            return f"未找到关于「{query}」的搜索结果。"

        lines = [f"搜索结果：{query}（共 {len(web_pages)} 条）\n"]
        for i, item in enumerate(web_pages, 1):
            title = item.get("name", "无标题")
            url = item.get("url", "")
            snippet = item.get("snippet", "")
            date = item.get("dateLastCrawled", "")

            lines.append(f"{i}. **{title}**")
            lines.append(f"   链接: {url}")
            if date:
                lines.append(f"   来源: {date}")
            if snippet:
                lines.append(f"   {snippet[:200]}")
            lines.append("")

        logger.info(f"博查搜索完成: '{query}' → {len(web_pages)} 条结果")
        return "\n".join(lines)

    except Exception as e:
        logger.warning(f"博查搜索失败: {type(e).__name__}: {e}")
        return None
