"""
日志配置
使用 loguru 提供统一的日志输出。
"""

import sys
from loguru import logger

# 移除默认 handler
logger.remove()

# 控制台输出：彩色、简洁（正式运行 INFO 级别，减少噪音）
logger.add(
    sys.stderr,
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <7}</level> | <cyan>{name}</cyan> - {message}",
    level="INFO",
)

# 文件输出：完整信息、按天轮转
logger.add(
    "logs/bot_{time:YYYY-MM-DD}.log",
    rotation="00:00",
    retention="30 days",
    format="{time:YYYY-MM-DD HH:mm:ss} | {level: <7} | {name}:{function}:{line} - {message}",
    level="INFO",
)
