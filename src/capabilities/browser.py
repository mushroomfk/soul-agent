"""
浏览器自动化能力
参考 OpenClaw 三层架构：Agent → Control → Browser
使用 browser-use 库实现，通过 CDP 协议控制 Chromium，模拟真人操作。

核心能力：
  - browse_and_act: AI 驱动的浏览任务（完整 Agent 循环）
  - take_snapshot: 页面快照（Browser 低级 API，不调 LLM）
  - request_login: 人工辅助登录（截图推送 QR 码 → 轮询 cookie 检测 → 保存 session）
"""

from __future__ import annotations

import asyncio
import random
import re
import time

import httpx

from src.config import llm_config, browser_config
from src.utils.logger import logger

# 人工辅助登录回调（由 main.py 注入，避免 browser 依赖 feishu）
_send_image_callback = None
_send_text_callback = None


def set_login_callbacks(send_image_fn, send_text_fn):
    """设置登录流程中推送截图/文案的回调（仿 research_agent 模式）"""
    global _send_image_callback, _send_text_callback
    _send_image_callback = send_image_fn
    _send_text_callback = send_text_fn


# Chromium 在低资源服务器上的启动优化参数
_LOW_RESOURCE_CHROME_ARGS = [
    "--disable-gpu",
    "--disable-software-rasterizer",
    "--renderer-process-limit=2",
    "--js-flags=--max-old-space-size=256",
    "--disable-remote-fonts",
]

# ── 反检测配置 ──────────────────────────────────────

# User-Agent 池（主流 Chrome 版本，Mac/Win/Linux 混合，每次启动随机选取）
_USER_AGENT_POOL = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
]

# 反检测 Chrome 启动参数（补充 browser-use 已有的 --disable-blink-features）
_ANTI_DETECT_CHROME_ARGS = [
    "--disable-infobars",
    "--window-size=1440,900",
]

# 反检测注入脚本：在每个新打开的页面执行，隐藏自动化特征
_ANTI_DETECT_JS = """() => {
    // 1. 隐藏 navigator.webdriver 标记
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });

    // 2. 伪造 navigator.plugins（正常浏览器至少有 3 个插件）
    Object.defineProperty(navigator, 'plugins', {
        get: () => {
            const arr = [
                { name: 'Chrome PDF Plugin', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
                { name: 'Chrome PDF Viewer', filename: 'mhjfbmdgcfjbbpaeojofohoefgiehjai', description: '' },
                { name: 'Native Client', filename: 'internal-nacl-plugin', description: '' }
            ];
            arr.item = (i) => arr[i];
            arr.namedItem = (n) => arr.find(p => p.name === n);
            arr.refresh = () => {};
            return arr;
        }
    });

    // 3. 伪造 navigator.languages（中文环境）
    Object.defineProperty(navigator, 'languages', {
        get: () => ['zh-CN', 'zh', 'en-US', 'en']
    });

    // 4. Canvas 指纹噪声（1bit 微扰，不破坏渲染，防跨会话追踪）
    const origToDataURL = HTMLCanvasElement.prototype.toDataURL;
    HTMLCanvasElement.prototype.toDataURL = function(type) {
        const ctx = this.getContext('2d');
        if (ctx) {
            const img = ctx.getImageData(0, 0, Math.min(this.width, 1), Math.min(this.height, 1));
            if (img.data.length > 0) img.data[0] = img.data[0] ^ 1;
            ctx.putImageData(img, 0, 0);
        }
        return origToDataURL.apply(this, arguments);
    };

    // 5. WebGL renderer 伪装为消费级 Intel 显卡
    const getParam = WebGLRenderingContext.prototype.getParameter;
    WebGLRenderingContext.prototype.getParameter = function(param) {
        if (param === 37445) return 'Intel Inc.';
        if (param === 37446) return 'Intel Iris OpenGL Engine';
        return getParam.apply(this, arguments);
    };
}"""


def _pick_user_agent() -> str:
    """随机选取一个 User-Agent（每次启动浏览器时调用）"""
    return random.choice(_USER_AGENT_POOL)


async def _inject_anti_detect(page) -> None:
    """
    向页面注入反检测脚本。
    失败仅记录 warning，不影响后续功能（降级保障）。
    """
    try:
        await page.evaluate(_ANTI_DETECT_JS)
        logger.debug("反检测脚本已注入")
    except Exception as e:
        logger.warning(f"反检测脚本注入失败（不影响功能）: {e}")

# 页面加载最大等待（秒）
_PAGE_LOAD_MAX_WAIT = 45


async def wait_page_ready(page, label: str = "page", extra_wait: float = 6) -> int:
    """
    等待 browser-use Page 对象完成导航和 DOM 加载。
    解决 new_page(url) 不等待导航完成的问题——直接 evaluate 会在 about:blank 上执行。

    Phase 1: URL 从 about:blank 变化（导航 commit）
    Phase 2: document.readyState === 'complete'（DOM 加载完成）
    Phase 3: 额外等 SPA JS 渲染时间

    Args:
        page: browser-use Page 对象
        label: 日志标识
        extra_wait: Phase 3 额外等待秒数（QR 码等动态内容可设更长）

    Returns:
        实际等待的总秒数
    """
    waited = 0
    # Phase 1: 等待导航 commit
    while waited < _PAGE_LOAD_MAX_WAIT:
        await asyncio.sleep(2)
        waited += 2
        try:
            url = await page.get_url()
            if url and url != "about:blank":
                logger.debug(f"[{label}] 导航已 commit: {url} ({waited}s)")
                break
        except Exception:
            pass

    # Phase 2: 等待 DOM 加载完成
    while waited < _PAGE_LOAD_MAX_WAIT:
        await asyncio.sleep(2)
        waited += 2
        try:
            state = await page.evaluate("() => document.readyState")
            if state == "complete":
                break
        except Exception:
            pass

    # Phase 3: 额外等待 SPA JS 渲染
    await asyncio.sleep(extra_wait)
    waited += int(extra_wait)
    logger.info(f"[{label}] 页面加载完成，总等待 {waited}s")
    return waited


# 人类行为模拟提示词（注入 browser-use Agent 的 system prompt）
HUMAN_BEHAVIOR_PROMPT = (
    "\n你正在模拟一个真实用户操作浏览器，必须遵守：\n"
    "1. 先观察页面结构，再执行操作，不要盲目点击\n"
    "2. 遇到弹窗、验证码、异常页面时暂停并报告\n"
    "3. 操作顺序要自然：先滚动浏览 → 再定位目标 → 最后操作\n"
    "4. 每次只做一个关键操作，观察结果后再继续\n"
    "5. 如果任务完成，立即结束，不要多余操作\n"
    "6. 用中文回复任务执行结果"
)


# ── 动态住宅代理（天启HTTP）──────────────────────────
# 缓存当前代理 IP 及其过期时间，避免每次启动都消耗配额
_proxy_cache: dict | None = None  # {"server": "http://ip:port", "expire_at": float}
_PROXY_SAFETY_MARGIN = 60  # 提前 60 秒视为过期，留安全余量

_TIME_PATTERN = re.compile(r"[?&]time=(\d+)")


async def _fetch_proxy() -> str | None:
    """
    从天启HTTP API 动态获取一个住宅代理 IP。
    返回 "http://ip:port" 格式，失败返回 None（回退直连）。
    """
    global _proxy_cache
    if not browser_config.proxy_api:
        return None

    # 缓存未过期时直接复用
    if _proxy_cache and time.time() < _proxy_cache["expire_at"] - _PROXY_SAFETY_MARGIN:
        return _proxy_cache["server"]

    try:
        # 确保请求 JSON 格式
        api_url = browser_config.proxy_api
        if "type=json" not in api_url:
            sep = "&" if "?" in api_url else "?"
            api_url = f"{api_url}{sep}type=json"

        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(api_url)
            data = resp.json()

        if data.get("code") != 1000 or not data.get("data"):
            logger.warning(f"代理 API 返回异常: {data}")
            _proxy_cache = None
            return None

        item = data["data"][0]
        server = f"http://{item['ip']}:{item['port']}"

        # 从 API URL 解析 time 参数计算过期时间
        m = _TIME_PATTERN.search(browser_config.proxy_api)
        ttl_minutes = int(m.group(1)) if m else 15
        _proxy_cache = {
            "server": server,
            "expire_at": time.time() + ttl_minutes * 60,
        }
        logger.info(f"已获取代理 IP: {server}（有效 {ttl_minutes} 分钟）")
        return server

    except Exception as e:
        logger.warning(f"获取代理 IP 失败，回退直连: {e}")
        _proxy_cache = None
        return None


class BrowserManager:
    """
    浏览器生命周期管理（单例）
    参考 OpenClaw 的 Profile 管理：支持 managed（自动启动）和 cdp（连接已有）两种模式。
    内置空闲超时回收；支持按站点加载/保存 session（storage_state），切换站点时重建实例。
    """

    _browser = None
    _last_used_at: float = 0
    _current_site: str | None = None  # 当前加载的 session 站点，切换时需重建
    _current_proxy: str | None = None  # 当前浏览器使用的代理地址
    _lock: asyncio.Lock | None = None  # 并发保护锁
    _active_tasks: int = 0  # 正在使用浏览器的任务数

    @classmethod
    def _get_lock(cls) -> asyncio.Lock:
        """惰性创建 asyncio.Lock（避免模块导入时无事件循环报错）"""
        if cls._lock is None:
            cls._lock = asyncio.Lock()
        return cls._lock

    @classmethod
    def acquire_task(cls):
        """标记一个任务开始使用浏览器"""
        cls._active_tasks += 1

    @classmethod
    def release_task(cls):
        """标记一个任务结束，同时刷新最后使用时间"""
        cls._active_tasks = max(0, cls._active_tasks - 1)
        cls._last_used_at = time.time()

    @classmethod
    def has_session(cls, site: str) -> bool:
        """检查指定站点是否已有保存的 session 文件"""
        path = browser_config.session_dir / f"{site}.json"
        return path.exists()

    @classmethod
    async def save_session(cls, site: str) -> None:
        """将当前浏览器的 cookie/storage 导出为 session 文件"""
        if cls._browser is None:
            logger.warning("无浏览器实例，无法保存 session")
            return
        browser_config.session_dir.mkdir(parents=True, exist_ok=True)
        path = browser_config.session_dir / f"{site}.json"
        await cls._browser.export_storage_state(output_path=path)
        logger.info(f"已保存 session: {site} -> {path}")

    @classmethod
    async def get_browser(cls, site: str | None = None):
        """获取浏览器实例（懒启动 + 空闲超时回收 + 动态代理），加锁防止并发创建。"""
        async with cls._get_lock():
            return await cls._get_browser_inner(site)

    @classmethod
    async def _get_browser_inner(cls, site: str | None = None):
        """get_browser 的实际逻辑，已在 Lock 保护下。"""
        from browser_use import Browser

        now = time.time()

        # 空闲超时回收（仅在无活跃任务时）
        if (
            cls._browser is not None
            and cls._last_used_at > 0
            and cls._active_tasks == 0
            and now - cls._last_used_at > browser_config.idle_timeout
        ):
            logger.info("浏览器空闲超时，自动关闭释放资源")
            await cls.close()

        # 代理已过期时：仅在无活跃任务时关闭旧实例
        if cls._browser is not None and _proxy_cache:
            if time.time() >= _proxy_cache["expire_at"] - _PROXY_SAFETY_MARGIN:
                if cls._active_tasks == 0:
                    logger.info("代理 IP 即将过期且无活跃任务，关闭浏览器以更换代理")
                    await cls.close()
                else:
                    logger.info(
                        f"代理 IP 即将过期，但有 {cls._active_tasks} 个活跃任务，"
                        "延迟到任务完成后再更换"
                    )

        # 切换站点时先关闭当前实例，再按新站点 session 重建
        if site is not None and (cls._browser is None or cls._current_site != site):
            if cls._browser is not None:
                await cls.close()

        if cls._browser is None:
            kwargs = {
                "headless": browser_config.headless,
                "user_data_dir": None,
                "wait_between_actions": 1.0,
                # 云服务器优化：跳过可执行文件搜索，直接指定路径
                "executable_path": browser_config.executable_path,
                # 关闭沙箱：自动添加 --no-sandbox, --no-zygote, --disable-dev-shm-usage 等
                "chromium_sandbox": False,
                # 禁用默认扩展（uBlock Origin 等），云服务器无法下载会导致启动卡死
                "enable_default_extensions": False,
                # 关闭不必要的功能，减少启动和运行开销
                "highlight_elements": False,
                "cross_origin_iframes": False,
                "auto_download_pdfs": False,
                # 低资源 + 反检测 Chrome 参数合并
                "args": _LOW_RESOURCE_CHROME_ARGS + _ANTI_DETECT_CHROME_ARGS,
                # 随机 User-Agent，降低指纹一致性
                "user_agent": _pick_user_agent(),
            }
            if browser_config.mode == "cdp":
                kwargs["cdp_url"] = f"http://localhost:{browser_config.chrome_debug_port}"

            # 动态住宅代理（天启HTTP：每次启动前获取新鲜 IP）
            proxy_server = await _fetch_proxy()
            if proxy_server:
                from browser_use.browser.profile import ProxySettings
                kwargs["proxy"] = ProxySettings(
                    server=proxy_server,
                    bypass="localhost,127.0.0.1",
                )
                cls._current_proxy = proxy_server

            # 按站点加载已保存的 session
            if site:
                session_path = browser_config.session_dir / f"{site}.json"
                if session_path.exists():
                    kwargs["storage_state"] = str(session_path.resolve())
                    logger.info(f"已加载 session: {site}")
                cls._current_site = site
            else:
                cls._current_site = None

            cls._browser = Browser(**kwargs)
            await cls._browser.start()
            proxy_info = f", proxy={cls._current_proxy}" if cls._current_proxy else ""
            logger.info(
                f"浏览器已启动（mode={browser_config.mode}, "
                f"headless={browser_config.headless}{proxy_info}）"
            )

        cls._last_used_at = now
        return cls._browser

    @classmethod
    async def close(cls):
        """关闭浏览器实例，释放资源"""
        if cls._browser is not None:
            try:
                await cls._browser.stop()
                logger.info("浏览器已关闭")
            except Exception as e:
                logger.warning(f"浏览器关闭异常: {e}")
            finally:
                cls._browser = None
                cls._last_used_at = 0
                cls._current_site = None
                cls._current_proxy = None


def _get_browser_model_name() -> str:
    """
    获取 browser-use 的模型名（自动剥离 Pydantic AI 的 'openai/' 前缀）。
    例: 'openai/gpt-5.3-codex' → 'gpt-5.3-codex'
    """
    model_name = llm_config.browser_model
    if "/" in model_name:
        model_name = model_name.split("/", 1)[1]
    return model_name


async def browse_and_act(
    task: str,
    url: str | None = None,
    max_steps: int | None = None,
    site: str | None = None,
) -> dict:
    """
    AI 驱动的浏览任务（完整 Agent 循环，模拟人类操作）。
    类比 OpenClaw: navigate → snapshot → act → screenshot。

    Args:
        task: 任务描述，如 "搜索XX并提取前5条结果"
        url: 起始 URL（可选）
        max_steps: 最大操作步数（可选，默认用配置值）
        site: 站点名（可选），传入则加载该站点的已保存 session，用于已登录态浏览
    """
    max_steps = max_steps or browser_config.max_steps
    total_timeout = max_steps * 10
    # 正常浏览任务至少需要数秒（页面加载 + 操作），低于此阈值视为假完成
    _MIN_REASONABLE_DURATION = 5.0
    acquired = False

    try:
        from browser_use import Agent, ChatOpenAI

        browser = await BrowserManager.get_browser(site=site)
        BrowserManager.acquire_task()
        acquired = True

        llm = ChatOpenAI(
            model=_get_browser_model_name(),
            api_key=llm_config.openai_api_key,
            base_url=llm_config.openai_base_url,
        )

        # 拼接完整任务（含起始 URL）
        full_task = task
        if url:
            full_task = f"先打开 {url}，然后 {task}"

        agent = Agent(
            task=full_task,
            llm=llm,
            browser=browser,
            max_actions_per_step=2,                      # 每步最多2个操作，更像人类
            extend_system_message=HUMAN_BEHAVIOR_PROMPT,  # 注入人类行为约束
            use_vision="auto",                            # 按需使用截图，控制 token 消耗
        )

        logger.info(f"浏览器任务开始: {full_task[:80]}... (max_steps={max_steps}, timeout={total_timeout}s)")
        start_time = time.time()
        history = await asyncio.wait_for(
            agent.run(max_steps=max_steps),
            timeout=total_timeout,
        )
        duration = time.time() - start_time
        result_text = history.final_result() or "浏览任务已完成"

        # 假成功检测：执行时间过短 或 Agent 自报有错误/未成功
        is_suspicious = (
            duration < _MIN_REASONABLE_DURATION
            or history.has_errors()
            or history.is_successful() is False
        )
        if is_suspicious and not history.is_successful():
            errors = [e for e in history.errors() if e is not None]
            error_summary = "; ".join(str(e)[:80] for e in errors[:3]) if errors else "未知异常"
            logger.warning(
                f"浏览器任务异常完成: duration={duration:.1f}s, "
                f"steps={len(history)}, errors={error_summary}"
            )
            return {
                "success": False,
                "result": f"浏览器任务未能正常完成（{error_summary}），请稍后重试。",
                "screenshot_base64": None,
            }

        logger.info(f"浏览器任务完成: {result_text[:100]}...")
        return {
            "success": True,
            "result": result_text,
            "screenshot_base64": None,
        }

    except asyncio.TimeoutError:
        logger.warning(f"浏览器任务超时（{total_timeout}s）: {task[:60]}...")
        return {
            "success": False,
            "result": f"浏览器任务超时（{total_timeout}秒），任务可能过于复杂，请简化后重试。",
            "screenshot_base64": None,
        }
    except ImportError as e:
        logger.warning(f"浏览器依赖未安装: {e}")
        return {
            "success": False,
            "result": "浏览器功能未就绪（browser-use 未安装），请用 fetch_page 工具替代。",
            "screenshot_base64": None,
        }
    except Exception as e:
        logger.error(f"浏览器任务失败: {e}")
        return {
            "success": False,
            "result": f"浏览器任务失败: {e}",
            "screenshot_base64": None,
        }
    finally:
        if acquired:
            BrowserManager.release_task()


async def take_snapshot(url: str, max_chars: int = 30000, site: str | None = None) -> dict:
    """
    页面快照：用浏览器加载页面，提取渲染后的文本内容 + 截图。
    使用 Browser 低级 API（Actor 模式），不启动 AI Agent，轻量高效。

    Args:
        url: 目标网页 URL
        max_chars: 最大返回字符数
        site: 站点名（可选），传入则加载该站点的已保存 session
    """
    page = None
    acquired = False
    try:
        browser = await BrowserManager.get_browser(site=site)
        BrowserManager.acquire_task()
        acquired = True
        page = await browser.new_page(url)

        # 等待页面完全加载（解决 new_page 不等导航完成的问题）
        await wait_page_ready(page, label="snapshot")

        # 注入反检测脚本（隐藏自动化特征）
        await _inject_anti_detect(page)

        # 提取页面文本：优先从语义容器提取，降级到 body.innerText
        text = ""
        try:
            text = await page.evaluate(
                "() => {"
                "  const el = document.querySelector('main, article, #content, .content, [role=main]');"
                "  return el ? el.innerText : document.body.innerText;"
                "}"
            )
        except Exception as e:
            text = f"文本提取失败: {e}"

        # 截图（page.screenshot() 直接返回 base64 字符串）
        screenshot_b64 = None
        try:
            screenshot_b64 = await page.screenshot()
        except Exception as e:
            logger.warning(f"页面截图失败: {e}")

        # 截断过长内容
        if text and len(text) > max_chars:
            text = text[:max_chars] + f"\n\n... (已截断，原文 {len(text)} 字)"

        logger.info(f"页面快照完成: {url} → {len(text)} 字")
        return {"text": text, "screenshot_base64": screenshot_b64}

    except ImportError as e:
        logger.warning(f"浏览器依赖未安装: {e}")
        return {
            "text": "浏览器功能未就绪（browser-use 未安装），请用 fetch_page 工具替代。",
            "screenshot_base64": None,
        }
    except Exception as e:
        logger.error(f"页面快照失败: {e}")
        return {
            "text": f"页面快照失败: {e}（可尝试用 fetch_page 替代）",
            "screenshot_base64": None,
        }
    finally:
        if page is not None:
            try:
                await browser.close_page(page)
            except Exception:
                pass
        if acquired:
            BrowserManager.release_task()


async def request_login(
    site: str,
    chat_id: str,
    login_url: str,
) -> dict:
    """
    人工辅助登录：打开登录页并截图推送给用户，轮询检测跳转后保存 session。

    Args:
        site: 站点名，用于保存 session 文件名
        chat_id: 飞书会话 ID，用于推送截图
        login_url: 登录页 URL（如小红书首页会跳转到登录）

    Returns:
        {"success": bool, "message": str}
    """
    try:
        from browser_use import Browser
    except ImportError as e:
        logger.warning(f"浏览器依赖未安装: {e}")
        return {"success": False, "message": "浏览器功能未就绪（browser-use 未安装）。"}

    if not _send_image_callback or not _send_text_callback:
        return {"success": False, "message": "登录回调未配置，无法推送截图。"}

    page = None
    browser = None
    acquired = False
    try:
        browser = await BrowserManager.get_browser(site=site)
        BrowserManager.acquire_task()
        acquired = True

        try:
            page = await browser.new_page(login_url)
        except (RuntimeError, Exception) as e:
            if "not started" in str(e).lower():
                logger.warning(f"浏览器已被回收，重新获取: {e}")
                browser = await BrowserManager.get_browser(site=site)
                page = await browser.new_page(login_url)
            else:
                raise

        # 等待登录页完全加载（QR 码需要 JS 渲染，extra_wait 设 8 秒）
        await wait_page_ready(page, label="login", extra_wait=8)

        # 注入反检测脚本（隐藏自动化特征）
        await _inject_anti_detect(page)

        # 使用 page 对象截图（确保截的是正确的 tab，而非 about:blank）
        screenshot_b64 = await page.screenshot()
        if not screenshot_b64:
            return {"success": False, "message": "登录页截图失败。"}

        # 推送给用户
        await _send_text_callback(chat_id, "请用手机扫描二维码登录，完成后我会自动保存会话。")
        await _send_image_callback(chat_id, screenshot_b64)

        # 记录登录前状态：URL + cookie 数量（双重检测）
        # 很多站点（如小红书）扫码后 URL 不变只是弹窗消失，必须靠 cookie 增量判断
        initial_url = await page.get_url()
        initial_cookies = await browser.cookies()
        initial_cookie_count = len(initial_cookies)
        logger.info(f"登录前状态: url={initial_url}, cookies={initial_cookie_count}")

        timeout = browser_config.login_timeout
        interval = 3
        elapsed = 0

        while elapsed < timeout:
            await asyncio.sleep(interval)
            elapsed += interval

            # 刷新最后使用时间，防止轮询期间浏览器被空闲超时回收
            BrowserManager._last_used_at = time.time()

            try:
                current_url = await page.get_url()
                current_cookies = await browser.cookies()
            except Exception as poll_err:
                # 浏览器在轮询期间被意外关闭（代理过期等）
                logger.warning(f"登录轮询中浏览器异常: {poll_err}")
                return {"success": False, "message": "登录过程中浏览器连接中断，请重试。"}

            new_cookie_count = len(current_cookies) - initial_cookie_count

            # 检测登录成功：URL 跳转 或 cookie 显著增加（新增 3+ 个 cookie 通常代表会话已建立）
            url_changed = current_url != initial_url
            cookies_increased = new_cookie_count >= 3

            if url_changed or cookies_increased:
                reason = "URL 跳转" if url_changed else f"新增 {new_cookie_count} 个 cookie"
                logger.info(f"检测到登录成功（{reason}），保存 session")
                await BrowserManager.save_session(site)
                return {"success": True, "message": "登录成功，会话已保存，后续浏览将自动带登录状态。"}

            # 每 15 秒给用户发一次进度提示
            if elapsed % 15 == 0 and elapsed > 0:
                await _send_text_callback(chat_id, f"仍在等待扫码…（{elapsed}/{timeout} 秒）")

        return {"success": False, "message": f"登录超时（{timeout} 秒），请重试或检查二维码是否过期。"}
    except Exception as e:
        logger.error(f"人工辅助登录失败: {e}")
        return {"success": False, "message": f"登录过程出错: {e}"}
    finally:
        if page and browser:
            try:
                await browser.close_page(page)
            except Exception:
                pass
        if acquired:
            BrowserManager.release_task()