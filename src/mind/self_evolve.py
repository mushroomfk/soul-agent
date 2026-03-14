"""
自主进化引擎（已弃用）

已迁移到 src.evolve.engine。本模块仅作兼容转发，请使用新模块。
"""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING

from src.utils.logger import logger

if TYPE_CHECKING:
    from src.pipeline import ChatContext

warnings.warn(
    "src.mind.self_evolve 已弃用，请使用 src.evolve.engine",
    DeprecationWarning,
    stacklevel=2,
)


async def maybe_evolve_after_chat(ctx: "ChatContext") -> None:
    """兼容转发：调用新进化引擎"""
    logger.debug("self_evolve.maybe_evolve_after_chat -> 转发到 evolve.engine")
    from src.evolve.engine import maybe_evolve_after_chat as _new
    await _new(ctx)
