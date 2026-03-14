"""
速率限制与防护工具
防止 API 调用过于频繁，保护七牛云 API 和飞书接口。
含 Per-Model Semaphore 并发控制（防止后台任务与主对话争抢 RPM）。
"""

from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict
from functools import wraps
from typing import Callable, Awaitable

from src.utils.logger import logger


class RateLimiter:
    """
    滑动窗口速率限制器。
    在指定时间窗口内，最多允许 max_calls 次调用。
    """

    def __init__(self, max_calls: int = 10, window_seconds: float = 60.0):
        self._max_calls = max_calls
        self._window = window_seconds
        self._calls: dict[str, list[float]] = defaultdict(list)

    def is_allowed(self, key: str = "default") -> bool:
        """检查是否允许调用"""
        now = time.monotonic()
        calls = self._calls[key]

        # 清理过期记录
        self._calls[key] = [t for t in calls if now - t < self._window]

        if len(self._calls[key]) >= self._max_calls:
            return False

        self._calls[key].append(now)
        return True

    def wait_time(self, key: str = "default") -> float:
        """需要等待多久才能下次调用（秒）"""
        now = time.monotonic()
        calls = [t for t in self._calls[key] if now - t < self._window]
        if len(calls) < self._max_calls:
            return 0.0
        # 最早那个调用什么时候过期
        return self._window - (now - calls[0])


# 全局限制器：每分钟最多 15 条消息处理
message_limiter = RateLimiter(max_calls=15, window_seconds=60)

# API 调用限制器：每分钟最多 30 次 LLM 调用
api_limiter = RateLimiter(max_calls=30, window_seconds=60)


async def retry_with_backoff(
    func: Callable[..., Awaitable],
    *args,
    max_retries: int = 3,
    base_delay: float = 2.0,
    **kwargs,
):
    """
    指数退避重试（仅重试可恢复错误：429 限流、网络超时、服务端 5xx）。
    不可恢复的错误（401 认证、400 参数等）直接抛出，不浪费重试次数。
    """
    from openai import RateLimitError, APIConnectionError, APITimeoutError, APIStatusError

    last_error = None
    for attempt in range(max_retries):
        try:
            return await func(*args, **kwargs)
        except (RateLimitError, APIConnectionError, APITimeoutError) as e:
            # 429 限流 / 网络连接失败 / 超时 → 重试
            last_error = e
            if attempt < max_retries - 1:
                # 指数退避 + 随机 jitter（防止并发 429 后同时重试的惊群效应）
                delay = base_delay * (2 ** attempt) + random.uniform(0, 1.0)
                logger.warning(f"重试 {attempt + 1}/{max_retries}，{delay:.1f}s 后重试: {e}")
                await asyncio.sleep(delay)
            else:
                logger.error(f"重试 {max_retries} 次后仍失败: {e}")
        except APIStatusError as e:
            # 5xx 服务端错误 → 重试；4xx 客户端错误（除 429）→ 直接抛出
            if e.status_code >= 500:
                last_error = e
                if attempt < max_retries - 1:
                    delay = base_delay * (2 ** attempt) + random.uniform(0, 1.0)
                    logger.warning(f"服务端 {e.status_code}，重试 {attempt + 1}/{max_retries}，{delay:.1f}s 后: {e}")
                    await asyncio.sleep(delay)
                else:
                    logger.error(f"重试 {max_retries} 次后仍失败: {e}")
            else:
                raise

    raise last_error


# ── Per-Model 并发控制（防止后台探索/研究任务与主对话争抢 RPM） ──

# 每个模型的最大并发 LLM 请求数
_MODEL_CONCURRENCY: dict[str, int] = {
    "claude-4.6-opus": 2,               # 核心对话，高优先级预留
    "qwen3-max-2026-01-23": 3,          # Mem0 事实提取/反思/沉淀/SubAgent 默认
    "gemini-3.0-pro-preview": 4,        # 轻量辅助任务（情绪/工具选择/自省）
    "minimax/minimax-m2.5": 2,          # 内心独白/自主触达
    "openai/gpt-5.3-codex": 2,          # 浏览器 Agent
    "qwen2.5-vl-72b-instruct": 2,      # 图片/截图分析（视觉模型）
    "doubao-seed-2.0-pro": 2,           # 视频理解
    "gemini-3.0-pro-image-preview": 2,  # 图片生成
    "moonshotai/kimi-k2.5": 3,          # Kimi 探索任务
    "z-ai/glm-5": 2,                    # 核心对话 429 降级（中文强 + 推理能力）
}
_DEFAULT_CONCURRENCY = 2

# 懒创建的信号量缓存（按模型名单例）
_semaphores: dict[str, asyncio.Semaphore] = {}


def get_model_semaphore(model: str) -> asyncio.Semaphore:
    """
    获取指定模型的并发信号量（懒创建单例）。
    限制同一模型的并发 LLM 请求数，超出的请求排队等待。
    """
    if model not in _semaphores:
        limit = _MODEL_CONCURRENCY.get(model, _DEFAULT_CONCURRENCY)
        _semaphores[model] = asyncio.Semaphore(limit)
    return _semaphores[model]


async def llm_call_with_semaphore(
    func: Callable[..., Awaitable],
    *args,
    model: str,
    max_retries: int = 3,
    base_delay: float = 2.0,
    **kwargs,
):
    """
    带并发控制 + 指数退避重试的 LLM 调用。
    先获取模型信号量（排队），再执行 retry_with_backoff。
    确保同一模型的并发请求不超过上限，避免 RPM 爆裂。
    """
    sem = get_model_semaphore(model)
    # model 被函数签名消费用于信号量查找，需要塞回 kwargs 转发给实际 API 调用
    kwargs["model"] = model
    async with sem:
        return await retry_with_backoff(
            func, *args, max_retries=max_retries, base_delay=base_delay, **kwargs,
        )
