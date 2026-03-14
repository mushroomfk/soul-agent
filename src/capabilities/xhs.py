"""
小红书能力模块
- xhs_extract: 通过 XHS-Downloader API 提取作品详情
- xhs_search: 通过浏览器自动化搜索小红书站内内容
Cookie 自动从人工辅助登录保存的浏览器 session 中读取。
"""

import asyncio
import json
from pathlib import Path
from urllib.parse import quote

import httpx

from src.config import browser_config
from src.utils.logger import logger

# API 超时（秒）：提取通常 5~15s，下载可能更久
_EXTRACT_TIMEOUT = 30
_DOWNLOAD_TIMEOUT = 120


def _load_xhs_cookie() -> str:
    """
    从 Playwright storage_state 文件中提取小红书 cookie，
    转换为 XHS-Downloader API 所需的 'name=value; name=value' 字符串格式。
    """
    session_path: Path = browser_config.session_dir / "xiaohongshu.json"
    if not session_path.exists():
        logger.warning("小红书 session 文件不存在，将以无 cookie 模式调用 API")
        return ""

    try:
        state = json.loads(session_path.read_text(encoding="utf-8"))
        cookies = state.get("cookies", [])
        # 只保留小红书域名的 cookie
        xhs_cookies = [
            c for c in cookies
            if ".xiaohongshu.com" in c.get("domain", "")
        ]
        if not xhs_cookies:
            logger.warning("session 文件中未找到小红书域名 cookie")
            return ""

        cookie_str = "; ".join(
            f"{c['name']}={c['value']}" for c in xhs_cookies
        )
        logger.debug(f"已加载 {len(xhs_cookies)} 条小红书 cookie")
        return cookie_str
    except Exception as e:
        logger.error(f"读取小红书 cookie 失败: {e}")
        return ""


def _format_result(data: dict) -> str:
    """将 API 返回的作品数据格式化为可读文本"""
    if not data:
        return "未获取到作品数据"

    parts = []

    # 基本信息
    if title := data.get("作品标题"):
        parts.append(f"标题：{title}")
    if desc := data.get("作品描述"):
        parts.append(f"正文：{desc}")
    if type_ := data.get("作品类型"):
        parts.append(f"类型：{type_}")

    # 作者信息
    if author := data.get("作者昵称"):
        line = f"作者：{author}"
        if author_id := data.get("作者ID"):
            line += f"（ID: {author_id}）"
        parts.append(line)

    # 互动数据
    metrics = []
    for key in ("点赞数量", "收藏数量", "评论数量", "分享数量"):
        if val := data.get(key):
            metrics.append(f"{key}: {val}")
    if metrics:
        parts.append("数据：" + " | ".join(metrics))

    # 发布时间
    if time_ := data.get("发布时间"):
        parts.append(f"发布时间：{time_}")

    # 标签
    if tags := data.get("作品标签"):
        if isinstance(tags, list):
            parts.append(f"标签：{'、'.join(str(t) for t in tags)}")
        else:
            parts.append(f"标签：{tags}")

    # 下载地址
    if urls := data.get("下载地址"):
        if isinstance(urls, list) and urls:
            parts.append(f"下载地址（共 {len(urls)} 个）：")
            for i, url in enumerate(urls, 1):
                parts.append(f"  {i}. {url}")
        elif isinstance(urls, str) and urls.strip():
            parts.append(f"下载地址：{urls}")

    return "\n".join(parts) if parts else "数据解析为空"


async def xhs_extract(url: str, download: bool = False) -> dict:
    """
    提取小红书作品详情。

    Args:
        url: 小红书作品链接（支持 explore、discovery/item、xhslink.com 短链）
        download: 是否同时下载文件到服务器

    Returns:
        {"success": bool, "message": str, "formatted": str, "raw": dict|None}
    """
    api_url = f"{browser_config.xhs_api_url}/xhs/detail"
    cookie = _load_xhs_cookie()

    payload = {
        "url": url,
        "download": download,
        "cookie": cookie or None,
    }

    timeout = _DOWNLOAD_TIMEOUT if download else _EXTRACT_TIMEOUT

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(api_url, json=payload)
            resp.raise_for_status()
            result = resp.json()

        data = result.get("data")
        message = result.get("message", "")

        if data:
            formatted = _format_result(data)
            logger.info(f"小红书提取成功: {message}")
            return {
                "success": True,
                "message": message,
                "formatted": formatted,
                "raw": data,
            }
        else:
            logger.warning(f"小红书提取失败: {message}")
            return {
                "success": False,
                "message": message or "未获取到数据",
                "formatted": "",
                "raw": None,
            }

    except httpx.ConnectError:
        msg = "XHS-Downloader API 未启动，请检查服务状态"
        logger.error(msg)
        return {"success": False, "message": msg, "formatted": "", "raw": None}
    except httpx.TimeoutException:
        msg = f"XHS-Downloader API 超时（{timeout}s）"
        logger.error(msg)
        return {"success": False, "message": msg, "formatted": "", "raw": None}
    except Exception as e:
        msg = f"小红书提取异常: {e}"
        logger.error(msg)
        return {"success": False, "message": msg, "formatted": "", "raw": None}


# ──────────────────────────────────────────────
# 小红书站内搜索
# ──────────────────────────────────────────────

# CSS 选择器配置：两套候选方案（primary + fallback），按优先级依次尝试
# 小红书前端可能改版，维护两套选择器提高鲁棒性
_XHS_SELECTORS = [
    {
        "name": "primary",
        "card": "section.note-item, div.note-item",
        "title": "a.title span, div.title span, a.title, div.title",
        "author": "span.author-wrapper span.name, a.author span.name, span.name",
        "link": 'a[href*="/explore/"], a[href*="/discovery/item/"], a.cover',
        "likes": "span.like-wrapper span.count, span.like-count, span.count",
    },
    {
        "name": "fallback",
        "card": "[class*=NoteCard], [class*=note-card], [class*=search-result-item]",
        "title": "[class*=title], h3, a > span:first-child",
        "author": "[class*=author], [class*=name], [class*=nickname]",
        "link": 'a[href*="/explore/"], a[href*="/discovery/"], a[href*="/search_result/"]',
        "likes": "[class*=like] [class*=count], [class*=like-count]",
    },
]

# 结构化提取 JavaScript 模板（通过 Python format 填入选择器，避免 JSON 传参复杂性）
_EXTRACT_SEARCH_JS_TEMPLATE = """() => {{
    const cards = document.querySelectorAll('{card}');
    if (!cards || cards.length === 0) return null;

    const results = [];
    for (const card of cards) {{
        const titleEl = card.querySelector('{title}');
        const authorEl = card.querySelector('{author}');
        const linkEl = card.querySelector('{link}');
        const likesEl = card.querySelector('{likes}');
        const coverImg = card.querySelector('img');

        const t = titleEl ? titleEl.innerText.trim() : '';
        const a = authorEl ? authorEl.innerText.trim() : '';
        const l = likesEl ? likesEl.innerText.trim() : '';
        const alt = coverImg ? (coverImg.alt || '').trim() : '';

        let href = '';
        if (linkEl) {{
            const h = linkEl.getAttribute('href') || '';
            if (h.startsWith('http')) href = h;
            else if (h.startsWith('/')) href = 'https://www.xiaohongshu.com' + h;
        }}

        if (t || alt) {{
            results.push({{ title: t || alt, author: a, link: href, likes: l }});
        }}
    }}
    return results.length > 0 ? JSON.stringify(results) : null;
}}"""

# 搜索结果最大返回条数
_MAX_SEARCH_RESULTS = 30


async def _scroll_and_load(page, card_selector: str, max_scrolls: int = 3) -> None:
    """
    多次递增滚动触发懒加载，检测卡片数量变化，连续 2 次无新增则提前停止。
    比原来的单次 scrollTo(50%) + sleep(2s) 更可靠。

    Args:
        page: browser-use Page 对象
        card_selector: 卡片 CSS 选择器（用于计数检测）
        max_scrolls: 最大滚动轮次
    """
    scroll_distances = [600, 800, 1000, 1200]
    no_change_count = 0
    prev_count = 0

    # 先获取初始卡片数
    try:
        count_js = f"() => document.querySelectorAll('{card_selector}').length"
        result = await page.evaluate(count_js)
        prev_count = int(result) if result else 0
    except Exception:
        pass

    for i in range(max_scrolls):
        distance = scroll_distances[i] if i < len(scroll_distances) else scroll_distances[-1]
        try:
            await page.evaluate(f"() => window.scrollBy(0, {distance})")
        except Exception:
            pass
        await asyncio.sleep(1.5)

        # 检测新增卡片数
        try:
            count_js = f"() => document.querySelectorAll('{card_selector}').length"
            result = await page.evaluate(count_js)
            current_count = int(result) if result else 0
        except Exception:
            current_count = prev_count

        if current_count <= prev_count:
            no_change_count += 1
            if no_change_count >= 2:
                logger.debug(f"懒加载检测：连续 {no_change_count} 次无新增，提前停止")
                break
        else:
            no_change_count = 0
            logger.debug(f"懒加载检测：卡片 {prev_count} → {current_count}")

        prev_count = current_count

    # 滚回顶部，确保后续提取覆盖全部内容
    try:
        await page.evaluate("() => window.scrollTo(0, 0)")
    except Exception:
        pass


async def _extract_search_results_structured(page) -> list[dict] | None:
    """
    用 CSS 选择器从页面提取结构化搜索结果。
    依次尝试 primary/fallback 选择器集，全部失败返回 None。

    Returns:
        成功时返回 [{"title", "author", "link", "likes"}, ...]，失败返回 None
    """
    for selector_set in _XHS_SELECTORS:
        try:
            # 用 Python format 填入选择器，生成完整的无参箭头函数
            js_code = _EXTRACT_SEARCH_JS_TEMPLATE.format(
                card=selector_set["card"],
                title=selector_set["title"],
                author=selector_set["author"],
                link=selector_set["link"],
                likes=selector_set["likes"],
            )
            result = await page.evaluate(js_code)
        except Exception as e:
            logger.debug(f"选择器集 {selector_set['name']} 提取异常: {e}")
            result = None

        if not result:
            # evaluate 对 JS null 返回空字符串，对异常返回 None
            continue

        # evaluate 对 JS 字符串直接返回，对对象/数组返回 json.dumps 结果
        try:
            if isinstance(result, str):
                parsed = json.loads(result)
                # 防御双重序列化：如果解析后仍是字符串，再解析一次
                if isinstance(parsed, str):
                    parsed = json.loads(parsed)
                items = parsed
            elif isinstance(result, list):
                items = result
            else:
                continue
        except (json.JSONDecodeError, TypeError):
            continue

        if items and len(items) > 0:
            logger.info(f"CSS 选择器 [{selector_set['name']}] 提取成功: {len(items)} 条结果")
            return items[:_MAX_SEARCH_RESULTS]

    logger.debug("所有 CSS 选择器集均未匹配，降级到 innerText")
    return None


def _format_structured_results(results: list[dict]) -> str:
    """
    将结构化搜索结果格式化为可读文本。
    格式：【序号】标题
           作者: xxx | 点赞: xxx
           链接: https://...

    Args:
        results: _extract_search_results_structured 返回的字典列表
    """
    lines: list[str] = []
    for i, item in enumerate(results, 1):
        title = item.get("title", "无标题")
        author = item.get("author", "")
        link = item.get("link", "")
        likes = item.get("likes", "")

        lines.append(f"【{i}】{title}")
        meta_parts = []
        if author:
            meta_parts.append(f"作者: {author}")
        if likes:
            meta_parts.append(f"点赞: {likes}")
        if meta_parts:
            lines.append(f"   {'  |  '.join(meta_parts)}")
        if link:
            lines.append(f"   链接: {link}")
        lines.append("")  # 空行分隔

    return "\n".join(lines).strip()


async def xhs_search(keyword: str) -> dict:
    """
    在小红书站内搜索关键词，返回结构化搜索结果。
    三层提取策略：精准 CSS 选择器 → innerText 降级 → 错误信息。

    Args:
        keyword: 搜索关键词，如"山野疗愈"

    Returns:
        {"success": bool, "text": str, "screenshot_base64": str|None, "url": str}
    """
    from src.capabilities.browser import BrowserManager

    search_url = (
        f"https://www.xiaohongshu.com/search_result"
        f"?keyword={quote(keyword)}&source=web_search_result_note"
    )

    has_session = (browser_config.session_dir / "xiaohongshu.json").exists()
    if not has_session:
        return {
            "success": False,
            "text": "未登录小红书，无法搜索站内内容。请先调用 login_browser 完成扫码登录。",
            "screenshot_base64": None,
            "url": search_url,
        }

    page = None
    extraction_method = "none"
    try:
        browser = await BrowserManager.get_browser(site="xiaohongshu")
        BrowserManager.acquire_task()
        page = await browser.new_page(search_url)

        from src.capabilities.browser import wait_page_ready, _inject_anti_detect
        await wait_page_ready(page, label="xhs_search")

        # 注入反检测脚本（隐藏自动化特征）
        await _inject_anti_detect(page)

        # 智能滚动触发懒加载（使用第一个选择器集的卡片选择器做计数检测）
        await _scroll_and_load(page, _XHS_SELECTORS[0]["card"])

        # 第一层：精准 CSS 选择器提取
        structured_results = await _extract_search_results_structured(page)
        if structured_results:
            extraction_method = "css_selector"
            text = _format_structured_results(structured_results)
        else:
            # 第二层：降级到 innerText（保持兼容）
            extraction_method = "innerText"
            text = ""
            try:
                text = await page.evaluate("() => document.body.innerText")
            except Exception as e:
                logger.warning(f"xhs_search innerText 提取失败: {e}")

        # 截图
        screenshot = None
        try:
            screenshot = await page.screenshot()
        except Exception as e:
            logger.warning(f"xhs_search 截图失败: {e}")

        success = bool(text and text.strip())
        if success:
            text = text[:30000]
            logger.info(
                f"小红书搜索完成: keyword={keyword}, "
                f"extraction={extraction_method}, 文本长度={len(text)}"
            )
        else:
            text = "搜索结果页面加载成功，但未能提取到文本内容。"
            logger.warning(f"小红书搜索文本为空: keyword={keyword}")

        return {
            "success": success,
            "text": text,
            "screenshot_base64": screenshot,
            "url": search_url,
        }

    except Exception as e:
        logger.error(f"小红书搜索失败: {e}")
        return {
            "success": False,
            "text": f"小红书搜索出错: {e}",
            "screenshot_base64": None,
            "url": search_url,
        }
    finally:
        # 确保页面始终被关闭，避免资源泄漏
        if page is not None:
            try:
                await browser.close_page(page)
            except Exception:
                pass
        BrowserManager.release_task()
